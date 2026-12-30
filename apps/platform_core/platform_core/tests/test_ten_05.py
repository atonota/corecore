# SPDX-License-Identifier: MIT
"""TEN-05: company isolation in background jobs.

Expected behaviour comes from task TEN-05:

- TEN-05-A: one worker runs a job of company A and then a job of company B. No site, user or
  permission context of the first job reaches the second one.
- TEN-05-B: an allowed operation of a company user succeeds in that company. The same operation
  queued by a user without the role of that company is refused.

The tests call the public SDK entry points: `platform_core.sdk.jobs.enqueue` in the request and
the queued method `platform_core.sdk.jobs.run_site_job` in the worker. Each company is an isolated
`ten-05` sample site. Frappe is a local stand-in. It keeps the site and the session user in
`frappe.local` like Frappe 16 (`frappe.connect` signs in Administrator, `frappe.set_user` changes
the user, `frappe.enqueue` stores the request user). No server, key or customer data is used.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk import jobs

SITE_A = "a.ten-05.localhost"
SITE_B = "b.ten-05.localhost"
WRITER_ROLE = "Note Writer"
JOB = f"{__name__}.add_note"


class StandInPermissionError(Exception):
	"""Raised like `frappe.PermissionError` when the session user lacks the role."""


class CompanySites:
	"""Two company sites, each with its own users, roles and notes."""

	PermissionError = StandInPermissionError

	def __init__(self, directory: dict[str, dict[str, set[str]]]):
		self.directory = directory
		self.notes: dict[str, list[tuple[str, str]]] = {site: [] for site in directory}
		self.local = SimpleNamespace()
		self.queue: list[tuple[str, dict]] = []

	@property
	def session(self):
		return self.local.session

	def open_request(self, site: str, user: str):
		self.local = SimpleNamespace(site=site, initialised=True, session=SimpleNamespace(user=user))

	def init(self, site, force=False, is_job=False):
		self.local = SimpleNamespace(site=site, initialised=True)

	def connect(self, set_admin_as_user=True):
		if set_admin_as_user:
			self.local.session = SimpleNamespace(user="Administrator")

	def set_user(self, user):
		self.local.session = SimpleNamespace(user=user)

	def destroy(self):
		self.local = SimpleNamespace()

	def enqueue(self, method, **kwargs):
		# Frappe 16 stores the request site and user with the queue entry.
		self.queue.append((method, {**kwargs, "_site": self.local.site, "_user": self.local.session.user}))

	def get_attr(self, path):
		module, name = path.rsplit(".", 1)
		return getattr(__import__(module, fromlist=[name]), name)

	def has_permission(self, doctype, ptype="read", doc=None, user=None, throw=False):
		user = user or self.local.session.user
		roles = self.directory.get(self.local.site, {}).get(user, set())
		allowed = user == "Administrator" or WRITER_ROLE in roles
		if not allowed and throw:
			raise StandInPermissionError(f"{user} may not {ptype} {doctype}")
		return allowed


def add_note(title: str):
	"""The job body. It writes one note on the open site after the normal permission check."""
	frappe = __import__("frappe")
	frappe.has_permission("Note", "create", throw=True)
	user = frappe.local.session.user
	frappe.notes[frappe.local.site].append((user, title))
	return (frappe.local.site, user, title)


def _job_fields(raw):
	fields = {key: field for key, field in raw.items() if not key.startswith("_")}
	for name in ("queue", "timeout", "enqueue_after_commit"):
		fields.pop(name, None)
	return fields


def run_cold_worker(frappe):
	"""A long-lived worker with no open site. It calls the queued method by its path."""
	frappe.local = SimpleNamespace()
	results = []
	for method, raw in frappe.queue:
		try:
			results.append(frappe.get_attr(method)(**_job_fields(raw)))
		except Exception as error:  # The worker records each failure.
			results.append(error)
		results.append(("after", getattr(frappe.local, "site", None), getattr(frappe.local, "session", None)))
	return results


def run_frappe_worker(frappe):
	"""Frappe 16 `execute_job`: init, connect, set the queued user, run, destroy."""
	frappe.local = SimpleNamespace()
	results = []
	for method, raw in frappe.queue:
		frappe.init(raw["_site"], force=True, is_job=True)
		frappe.connect()
		frappe.set_user(raw["_user"])
		try:
			results.append(frappe.get_attr(method)(**_job_fields(raw)))
		except Exception as error:
			results.append(error)
		finally:
			frappe.destroy()
		results.append(("after", getattr(frappe.local, "site", None), getattr(frappe.local, "session", None)))
	return results


WORKERS = {"cold worker": run_cold_worker, "frappe execute_job": run_frappe_worker}


def _company_sites():
	return CompanySites(
		{
			SITE_A: {"writer@a.ten-05.test": {WRITER_ROLE}, "reader@a.ten-05.test": {"Note Reader"}},
			SITE_B: {"writer@b.ten-05.test": {WRITER_ROLE}, "reader@b.ten-05.test": {"Note Reader"}},
		}
	)


class TestTEN05CompanyIsolationInBackgroundJobs(unittest.TestCase):
	def test_ten_05_a_one_worker_runs_two_companies_without_context_leak(self):
		for worker_name, worker in WORKERS.items():
			with self.subTest(worker=worker_name):
				frappe = _company_sites()
				with patch.dict("sys.modules", {"frappe": frappe}):
					frappe.open_request(SITE_A, "writer@a.ten-05.test")
					jobs.enqueue(JOB, title="A plan")
					frappe.open_request(SITE_B, "reader@b.ten-05.test")
					jobs.enqueue(JOB, title="B plan")
					results = worker(frappe)

				# Company A's job runs on site A as its own writer.
				self.assertEqual(results[0], (SITE_A, "writer@a.ten-05.test", "A plan"))
				self.assertEqual(results[1], ("after", None, None))
				# Company B's job does not inherit site A, the writer or an Administrator session.
				self.assertIsInstance(results[2], StandInPermissionError)
				self.assertIn("reader@b.ten-05.test", str(results[2]))
				self.assertEqual(results[3], ("after", None, None))
				self.assertEqual(frappe.notes, {SITE_A: [("writer@a.ten-05.test", "A plan")], SITE_B: []})

	def test_ten_05_b_allowed_company_operation_succeeds_and_role_is_checked(self):
		for worker_name, worker in WORKERS.items():
			with self.subTest(worker=worker_name):
				frappe = _company_sites()
				with patch.dict("sys.modules", {"frappe": frappe}):
					frappe.open_request(SITE_A, "writer@a.ten-05.test")
					jobs.enqueue(JOB, title="allowed")
					frappe.open_request(SITE_A, "reader@a.ten-05.test")
					jobs.enqueue(JOB, title="refused")
					frappe.open_request(SITE_B, "writer@b.ten-05.test")
					jobs.enqueue(JOB, title="other company")
					results = worker(frappe)

				self.assertEqual(results[0], (SITE_A, "writer@a.ten-05.test", "allowed"))
				self.assertIsInstance(results[2], StandInPermissionError)
				self.assertEqual(results[4], (SITE_B, "writer@b.ten-05.test", "other company"))
				self.assertEqual(
					frappe.notes,
					{
						SITE_A: [("writer@a.ten-05.test", "allowed")],
						SITE_B: [("writer@b.ten-05.test", "other company")],
					},
				)

	def test_user_comes_only_from_the_request(self):
		frappe = _company_sites()
		with patch.dict("sys.modules", {"frappe": frappe}):
			frappe.open_request(SITE_A, "reader@a.ten-05.test")
			with self.assertRaises(ValueError):
				jobs.enqueue(JOB, title="spoof", job_user="Administrator")
			self.assertEqual(frappe.queue, [])
			# A job of company A is refused by a worker that holds company B.
			frappe.open_request(SITE_B, "writer@b.ten-05.test")
			with self.assertRaises(jobs.SiteMismatchError):
				jobs.run_site_job(job_site=SITE_A, job_method=JOB, job_kwargs={"title": "x"})
		self.assertEqual(frappe.notes, {SITE_A: [], SITE_B: []})


if __name__ == "__main__":
	unittest.main()
