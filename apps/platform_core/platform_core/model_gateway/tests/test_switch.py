# SPDX-License-Identifier: MIT
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.model_gateway import adapters, api, gateway, large_file


class TestSiteSwitch(IntegrationTestCase):
	def test_disabled_gateway_calls_never_reach_adapter(self):
		frappe.db.set_single_value("PLT AI Settings", "disable_ai", 1)
		with patch.object(adapters, "complete") as provider:
			for entry, args in (
				(gateway.complete, ("fixture", [])),
				(gateway.complete_chunk, ("fixture", "chunk", [], 8)),
			):
				with (
					self.subTest(entry=entry.__name__),
					patch.object(
						frappe.db, "get_singles_dict", wraps=frappe.db.get_singles_dict
					) as settings_read,
				):
					with self.assertRaises(frappe.PermissionError):
						entry(*args)
					settings_read.assert_called_once_with("PLT AI Settings")
			provider.assert_not_called()

	def test_chunk_goes_through_complete(self):
		with patch.object(gateway, "complete", return_value={"text": "ok"}) as completion:
			self.assertEqual(gateway.complete_chunk("fixture", "chunk", [], 8), {"text": "ok"})
		completion.assert_called_once_with("fixture", [], limit=8, tag="chunk")

	def test_disabled_file_entries_change_nothing(self):
		job = frappe.get_doc(
			{
				"doctype": large_file.JOB,
				"route": str(uuid4()),
				"source_file": "fixture-file",
				"instruction": "Summarize.",
				"output_limit": 64,
				"status": "planned",
				"chunks": [
					{"chunk_index": 0, "status": "planned"},
					{"chunk_index": 1, "status": "failed", "failure_code": "rate_limited"},
				],
			}
		).insert(ignore_permissions=True, ignore_links=True, ignore_mandatory=True)
		before = self._state(job.name)
		jobs = frappe.db.count(large_file.JOB)
		frappe.db.set_single_value("PLT AI Settings", "disable_ai", 1)
		with (
			patch.object(frappe, "enqueue") as queue,
			patch.object(large_file, "create_job") as create,
			patch.object(large_file, "start_job") as start,
			patch.object(large_file, "retry_chunk") as retry,
		):
			for entry, args in (
				(api.create_file_job, ("fixture-route", "fixture-file", "Summarize.")),
				(api.start_file_job, (job.name,)),
				(api.retry_file_chunk, (job.name, 1)),
			):
				with self.subTest(entry=entry.__name__), self.assertRaises(frappe.PermissionError):
					entry(*args)
			for spy in (create, start, retry, queue):
				spy.assert_not_called()
		self.assertEqual(self._state(job.name), before)
		self.assertEqual(frappe.db.count(large_file.JOB), jobs)

	def _state(self, name):
		job = frappe.get_doc(large_file.JOB, name)
		chunks = [(chunk.chunk_index, chunk.status, chunk.failure_code) for chunk in job.chunks]
		return job.status, job.failure_code, chunks
