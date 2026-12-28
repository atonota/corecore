# SPDX-License-Identifier: MIT
"""CC-185: a background job carries the site of the request that queued it.

Expected behaviour comes from task CC-185:

- CC-185-A: jobs A and B are queued on two sites and run one after the other in one worker
  process. Each job runs on its own site.
- CC-185-B: a job arrives without a site. The job does not run on the site of an earlier job.

The tests call the public SDK entry points: `platform_core.sdk.jobs.enqueue` in the request and
the queued method `platform_core.sdk.jobs.run_site_job` in the worker. Frappe is a local stand-in
that keeps the site in `frappe.local` like the real framework. Each case builds its own stand-in,
so the two cases share no state. No server, key or customer data is used.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk import jobs

SEEN: list[tuple[str | None, dict]] = []


def record_site(**kwargs):
	"""The job body. It records the site it runs on."""
	frappe = __import__("frappe")
	SEEN.append((getattr(frappe.local, "site", None), kwargs))


class LocalFrappe:
	"""Keeps the active site in `local`, like `frappe.init`, `frappe.connect` and `frappe.destroy`."""

	def __init__(self):
		self.local = SimpleNamespace()
		self.queue: list[tuple[str, dict]] = []
		self.events: list[tuple[str, str | None]] = []

	def open_request(self, site):
		self.local = SimpleNamespace(site=site, initialised=True)

	def init(self, site, force=False):
		self.local = SimpleNamespace(site=site, initialised=True)
		self.events.append(("init", site))

	def connect(self):
		self.events.append(("connect", self.local.site))

	def set_user(self, user):
		self.local.session = SimpleNamespace(user=user)

	def destroy(self):
		self.events.append(("destroy", getattr(self.local, "site", None)))
		self.local = SimpleNamespace()

	def enqueue(self, method, **kwargs):
		# Frappe adds the request site to the queue entry. The worker opens that site.
		self.queue.append((method, {**kwargs, "_worker_site": getattr(self.local, "site", None)}))

	def get_attr(self, path):
		module, name = path.rsplit(".", 1)
		return getattr(__import__(module, fromlist=[name]), name)


def run_queue_in_one_worker(frappe, entries):
	"""A long-lived worker process with no open site. It calls the queued method by its path."""
	frappe.local = SimpleNamespace()
	results = []
	for method, kwargs in entries:
		job = {key: field for key, field in kwargs.items() if not key.startswith("_")}
		for name in ("queue", "timeout", "enqueue_after_commit"):
			job.pop(name, None)
		try:
			results.append(frappe.get_attr(method)(**job))
		except Exception as error:  # The worker records each failure.
			results.append(error)
	return results


class TestCC185SiteContextInBackgroundJobs(unittest.TestCase):
	def setUp(self):
		SEEN.clear()

	def test_cc_185_a_jobs_a_and_b_each_run_on_their_own_site(self):
		frappe = LocalFrappe()
		with patch.dict("sys.modules", {"frappe": frappe}):
			frappe.open_request("a.cc-185.localhost")
			jobs.enqueue(f"{__name__}.record_site", note="A")
			frappe.open_request("b.cc-185.localhost")
			jobs.enqueue(f"{__name__}.record_site", note="B")

			self.assertEqual([entry[0] for entry in frappe.queue], [jobs.RUNNER] * 2)
			frappe.events.clear()
			results = run_queue_in_one_worker(frappe, frappe.queue)

		self.assertEqual(results, [None, None])
		self.assertEqual(SEEN, [("a.cc-185.localhost", {"note": "A"}), ("b.cc-185.localhost", {"note": "B"})])
		self.assertEqual(
			frappe.events,
			[
				("init", "a.cc-185.localhost"),
				("connect", "a.cc-185.localhost"),
				("destroy", "a.cc-185.localhost"),
				("init", "b.cc-185.localhost"),
				("connect", "b.cc-185.localhost"),
				("destroy", "b.cc-185.localhost"),
			],
		)
		# The worker holds no site after the last job.
		self.assertIsNone(getattr(frappe.local, "site", None))

	def test_cc_185_b_job_without_site_does_not_use_the_earlier_company(self):
		frappe = LocalFrappe()
		with patch.dict("sys.modules", {"frappe": frappe}):
			frappe.open_request("onceki.cc-185.localhost")
			jobs.enqueue(f"{__name__}.record_site", note="onceki")
			old_job = frappe.queue[0]
			unsigned = (jobs.RUNNER, {**old_job[1], "job_site": None})
			blank = (jobs.RUNNER, {**old_job[1], "job_site": "  "})
			results = run_queue_in_one_worker(frappe, [old_job, unsigned, blank])

			# A worker still holding the earlier site context does not hand it to the job either.
			frappe.open_request("onceki.cc-185.localhost")
			with self.assertRaises(jobs.MissingSiteError):
				jobs.run_site_job(job_site=None, job_method=f"{__name__}.record_site", job_kwargs={})

			# A request without a site cannot queue a job at all.
			frappe.local = SimpleNamespace()
			with self.assertRaises(jobs.MissingSiteError):
				jobs.enqueue(f"{__name__}.record_site", note="sitesiz")

		self.assertIsNone(results[0])
		self.assertIsInstance(results[1], jobs.MissingSiteError)
		self.assertIsInstance(results[2], jobs.MissingSiteError)
		self.assertEqual(SEEN, [("onceki.cc-185.localhost", {"note": "onceki"})])
		self.assertEqual(len(frappe.queue), 1)

	def test_site_comes_only_from_the_request(self):
		frappe = LocalFrappe()
		with patch.dict("sys.modules", {"frappe": frappe}):
			frappe.open_request("a.cc-185.localhost")
			for name in ("site", "job_site", "job_method", "job_kwargs"):
				with self.subTest(name=name), self.assertRaises(ValueError):
					jobs.enqueue(f"{__name__}.record_site", **{name: "b.cc-185.localhost"})
			self.assertEqual(frappe.queue, [])

			# A worker that opened another site refuses the job instead of running it there.
			with self.assertRaises(jobs.SiteMismatchError):
				jobs.run_site_job(
					job_site="b.cc-185.localhost", job_method=f"{__name__}.record_site", job_kwargs={}
				)
		self.assertEqual(SEEN, [])

	def test_worker_that_opened_the_same_site_keeps_its_own_lifecycle(self):
		# The Frappe worker opens the queued site itself and closes it after the job.
		frappe = LocalFrappe()
		with patch.dict("sys.modules", {"frappe": frappe}):
			frappe.open_request("a.cc-185.localhost")
			jobs.run_site_job(
				job_site="a.cc-185.localhost", job_method=f"{__name__}.record_site", job_kwargs={"note": "A"}
			)
		self.assertEqual(SEEN, [("a.cc-185.localhost", {"note": "A"})])
		self.assertEqual(frappe.events, [])
		self.assertEqual(frappe.local.site, "a.cc-185.localhost")

	def test_context_is_cleared_when_the_job_fails(self):
		frappe = LocalFrappe()
		with patch.dict("sys.modules", {"frappe": frappe}):
			frappe.open_request("a.cc-185.localhost")
			jobs.enqueue(f"{__name__}.missing_function")
			results = run_queue_in_one_worker(frappe, frappe.queue)
		self.assertIsInstance(results[0], AttributeError)
		self.assertEqual(frappe.events[-1], ("destroy", "a.cc-185.localhost"))
		self.assertIsNone(getattr(frappe.local, "site", None))


if __name__ == "__main__":
	unittest.main()
