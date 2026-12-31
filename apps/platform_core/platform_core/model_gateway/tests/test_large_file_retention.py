# SPDX-License-Identifier: MIT
"""Large file jobs: chunk text lives only while the job runs (G-156, AJA-725 finding 2)."""

import unittest
from unittest.mock import patch

from platform_core.model_gateway import large_file, policy
from platform_core.model_gateway.tests.test_large_file import FakeJob, _model, _store_db, _target


class TextRetentionTests(unittest.TestCase):
	"""Chunk text lives only while the job runs (AJA-725, finding 2)."""

	def _run(self, job, provider, function, *args, rebuilt=None):
		store = {chunk.name: chunk for chunk in job.chunks}
		with (
			patch.object(large_file, "_job", return_value=job),
			patch.object(large_file, "_lock_chunk", side_effect=lambda name: store[name]),
			patch.object(large_file, "_source_texts", return_value=rebuilt or []) as source,
			patch.object(large_file.frappe, "db", _store_db(job)),
			patch.object(large_file.frappe, "enqueue"),
			patch.object(large_file.frappe, "log_error") as log_error,
			patch.object(large_file.gateway, "complete_chunk", side_effect=provider) as send,
		):
			function(*args)
		return send, log_error, source

	def _texts(self, job):
		return [chunk.content for chunk in job.chunks]

	def test_no_chunk_text_remains_after_a_successful_job(self):
		job = FakeJob(["queued", "queued", "queued"])
		self._run(job, lambda route, tag, messages, limit: {"text": "answer"}, large_file.run_job, "job-1")
		self.assertEqual(job.status, "completed")
		self.assertEqual(self._texts(job), [None, None, None])
		self.assertEqual([chunk.byte_count for chunk in job.chunks], [6, 6, 6])
		self.assertEqual([chunk.result for chunk in job.chunks], ["answer"] * 3)

	def test_no_chunk_text_remains_after_a_failed_job(self):
		job = FakeJob(["queued", "queued", "queued"])

		def provider(route, tag, messages, limit):
			if tag.index == 1:
				raise policy.Denied(503, "provider_unavailable")
			return {"text": "answer"}

		self._run(job, provider, large_file.run_job, "job-1")
		self.assertEqual(job.status, "failed")
		self.assertEqual(self._texts(job), [None, None, None])

	def test_a_finished_job_clears_text_its_chunks_still_hold(self):
		job = FakeJob(["done", "failed", "queued"])
		self._run(job, lambda route, tag, messages, limit: {"text": "answer"}, large_file.run_job, "job-1")
		self.assertEqual(self._texts(job), [None, None, None])

	def test_text_of_a_running_job_stays_until_its_chunk_is_answered(self):
		job = FakeJob(["queued", "queued"])
		seen = []

		def provider(route, tag, messages, limit):
			seen.append(self._texts(job))
			return {"text": "answer"}

		self._run(job, provider, large_file.run_job, "job-1")
		self.assertEqual(seen, [["text 0", "text 1"], [None, "text 1"]])

	def test_chunk_text_is_not_written_to_the_error_log(self):
		job = FakeJob(["queued"])

		def provider(route, tag, messages, limit):
			raise RuntimeError(messages[1]["content"])

		_send, log_error, _source = self._run(job, provider, large_file.run_job, "job-1")
		log_error.assert_called_once()
		logged = repr(log_error.call_args)
		self.assertNotIn("text 0", logged)
		# A message is given, so Frappe does not add a traceback with local variables.
		self.assertTrue(log_error.call_args.args[1:] or log_error.call_args.kwargs.get("message"))
		self.assertEqual(self._texts(job), [None])

	def test_retry_rebuilds_the_text_from_the_file_and_does_not_store_it(self):
		job = FakeJob(["done", "failed"])
		job.status = "failed"
		for chunk in job.chunks:
			chunk.content, chunk.byte_count = None, 600
		job.chunks[1].status = "queued"
		targets = [_target("api-1", "acc-1", _model(1100))]
		with patch.object(large_file.gateway, "route_targets", return_value=("fixture-route", targets)):
			send, _log, source = self._run(
				job,
				lambda route, tag, messages, limit: {"text": "answer"},
				large_file.run_chunk,
				"job-1",
				1,
				rebuilt=["a" * 600, "b" * 600],
			)
		source.assert_called_once_with(job, 2)
		self.assertEqual(send.call_args.args[2][1]["content"], "b" * 600)
		self.assertEqual(job.chunks[1].status, "done")
		self.assertEqual(self._texts(job), [None, None])

	def test_retry_refuses_text_that_no_longer_matches_the_plan(self):
		job = FakeJob(["done", "queued"])
		for chunk in job.chunks:
			chunk.content, chunk.byte_count = None, 600
		targets = [_target("api-1", "acc-1", _model(1100))]
		with patch.object(large_file.gateway, "route_targets", return_value=("fixture-route", targets)):
			send, _log, _source = self._run(
				job,
				lambda route, tag, messages, limit: {"text": "answer"},
				large_file.run_chunk,
				"job-1",
				1,
				rebuilt=["a" * 600, "c" * 500],
			)
		send.assert_not_called()
		self.assertEqual((job.chunks[1].status, job.chunks[1].failure_code), ("failed", "source_changed"))


if __name__ == "__main__":
	unittest.main()
