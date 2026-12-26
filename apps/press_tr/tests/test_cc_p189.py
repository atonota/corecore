# SPDX-License-Identifier: AGPL-3.0
"""CC-P189: a company site setup is not finished before Press finished its work.

Press opens the site and writes its settings with Agent jobs that run later. The request waits in
the "Settings Queued" step. Two `doc_events` hooks of press_tr end it:

- The request is Done when the Press `Site` is "Active" and the settings job succeeded.
- The request is Failed when the settings job failed. An "Error Log" row records why.

The tests call the product as Press does. The panel calls `request_company_site` and
`company_site_progress`. Press runs the hooks that `hooks.py` registers. The real
`PressSiteService` runs too. Only Press itself is a stand-in: `press.api.site.new` opens no
site, and the settings job is a row in a small in-memory table. Each test builds its own
table, so a separate test Press is used per test and no live system is touched.

Run: python3.14 -B -m unittest apps/press_tr/tests/test_cc_p189.py -v
"""

import ast
import copy
import importlib
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

PRESS_TR = Path(__file__).resolve().parents[1]
REQUEST_DOCTYPE = "PTR Site Setup Request"
REQUEST_NUMBER = "7c1d9e2a-4b3f-4a6c-8d5e-1f2a3b4c5d6e"
TEAM = "team-cc-p189"
COMPANY = "Örnek Şirket A.Ş."
MODULES = ("press_tr.site_setup", "press_tr.api.site_setup")


class Row(dict):
	__getattr__ = dict.get


class ValidationError(Exception):
	http_status_code = 417


class DuplicateEntryError(Exception):
	pass


class DoesNotExistError(ValidationError):
	http_status_code = 404


class TestPress:
	"""A separate test Press. Setup requests are transactional. Press rows change at once."""

	def __init__(self):
		self.committed: dict[str, Row] = {}
		self.pending: dict[str, Row] | None = None
		self.sites: dict[str, Row] = {}
		self.jobs: dict[str, Row] = {}
		self.error_logs: list[dict] = []
		self.sent_mail: list[dict] = []

	@property
	def rows(self):
		if self.pending is None:
			self.pending = copy.deepcopy(self.committed)
		return self.pending

	def commit(self):
		if self.pending is not None:
			self.committed = self.pending
		self.pending = None

	def rollback(self):
		self.pending = None

	def insert(self, name, values):
		if name in self.rows:
			raise DuplicateEntryError(name)
		self.rows[name] = Row(values)

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		if doctype == "Site":
			return self.sites[name][fields]
		if doctype == "Agent Job":
			return self.jobs[name][fields]
		if doctype != REQUEST_DOCTYPE or not as_dict:
			raise AssertionError(f"Unexpected read of {doctype}.")
		row = self.rows.get(name)
		return Row({field: row.get(field) for field in fields}) if row else None

	def get_all(self, doctype, filters, fields):
		if doctype != REQUEST_DOCTYPE:
			raise AssertionError(f"Unexpected list of {doctype}.")
		return [
			Row({"name": name, **{field: row.get(field) for field in fields if field != "name"}})
			for name, row in self.rows.items()
			if all(row.get(key) == expected for key, expected in filters.items())
		]

	def set_value(self, doctype, name, values, update_modified=True):
		if doctype != REQUEST_DOCTYPE:
			raise AssertionError("press_tr must not change Press records.")
		self.rows[name].update(values)

	def delete(self, doctype, filters):
		row = self.rows.get(filters["name"])
		if row and all(row.get(key) == expected for key, expected in filters.items() if key != "name"):
			del self.rows[filters["name"]]

	# Press side. These stand for Press code, not for press_tr code.
	def new_site(self, values):
		site = f"{values['name']}.example.test"
		self.sites[site] = Row(name=site, status="Pending", team=TEAM)
		return {"site": site}

	def site_doc(self, site):
		press = self

		class SiteDoc:
			def update_site_config(self, config):
				# Press queues an "Update Site Configuration" Agent job and returns it.
				job = f"job-{len(press.jobs) + 1}"
				press.jobs[job] = Row(
					name=job, status="Undelivered", job_type="Update Site Configuration", site=site
				)
				return types.SimpleNamespace(name=job)

		return SiteDoc()


def fake_frappe(press):
	frappe = types.ModuleType("frappe")
	frappe.ValidationError = ValidationError
	frappe.DuplicateEntryError = DuplicateEntryError
	frappe.DoesNotExistError = DoesNotExistError
	frappe.conf = Row(
		press_tr_company_site={
			"group": "bench-cc-p189",
			"plan": "tr-start",
			"site_config": {"identity_brand_name": "Atonota"},
		}
	)
	frappe.local = types.SimpleNamespace(headers={})
	frappe.whitelist = lambda **kwargs: lambda function: function
	frappe._ = lambda text, context=None: text

	def throw(message, exc=ValidationError):
		raise exc(message)

	class Doc:
		def __init__(self, values):
			self.values = dict(values)

		def insert(self, ignore_permissions=False, set_name=None):
			press.insert(
				set_name, {key: field_value for key, field_value in self.values.items() if key != "doctype"}
			)
			return self

	def get_doc(doctype, name=None):
		if isinstance(doctype, dict):
			return Doc(doctype)
		if doctype == "Site":
			return press.site_doc(name)
		raise AssertionError(f"Unexpected document {doctype}.")

	def log_error(title=None, message=None, reference_doctype=None, reference_name=None):
		press.error_logs.append(
			{
				"title": title,
				"message": message,
				"reference_doctype": reference_doctype,
				"reference_name": reference_name,
			}
		)

	frappe.throw = throw
	frappe.get_doc = get_doc
	frappe.get_all = press.get_all
	frappe.log_error = log_error
	frappe.sendmail = lambda **kwargs: press.sent_mail.append(kwargs)
	frappe.get_request_header = lambda name: frappe.local.headers.get(name)
	frappe.db = press
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = datetime.now
	frappe_utils.get_datetime = lambda moment: moment
	frappe_utils.add_to_date = lambda moment, seconds=0: moment + timedelta(seconds=seconds)
	return frappe, frappe_utils


def registered_hooks():
	"""The `doc_events` of press_tr, read from hooks.py as Frappe reads them."""
	tree = ast.parse((PRESS_TR / "press_tr" / "hooks.py").read_text(encoding="utf-8"))
	node = next(
		node for node in tree.body if isinstance(node, ast.Assign) and node.targets[0].id == "doc_events"
	)
	return ast.literal_eval(node.value)


class SetupWaitsForPressTest(unittest.TestCase):
	def setUp(self):
		self.press = TestPress()
		frappe, frappe_utils = fake_frappe(self.press)
		self.frappe = frappe
		exceptions = types.ModuleType("werkzeug.exceptions")
		exceptions.ServiceUnavailable = type("ServiceUnavailable", (Exception,), {"code": 503})
		customer = types.ModuleType("press_tr.press_identity.customer")
		customer.team_admin = lambda allowed_fields: Row(name=TEAM)
		api_package = types.ModuleType("press_tr.api")
		api_package.__path__ = [str(PRESS_TR / "press_tr" / "api")]
		press_package = types.ModuleType("press")
		press_package.__path__ = []
		press_api = types.ModuleType("press.api")
		press_api.__path__ = []
		press_site_api = types.ModuleType("press.api.site")
		press_site_api.new = self.press.new_site
		modules = patch.dict(
			sys.modules,
			{
				"frappe": frappe,
				"frappe.utils": frappe_utils,
				"werkzeug": types.ModuleType("werkzeug"),
				"werkzeug.exceptions": exceptions,
				"press": press_package,
				"press.api": press_api,
				"press.api.site": press_site_api,
				"press_tr.api": api_package,
				"press_tr.press_identity.customer": customer,
			},
		)
		modules.start()
		self.addCleanup(modules.stop)
		path = patch.object(sys, "path", [str(PRESS_TR), *sys.path])
		path.start()
		self.addCleanup(path.stop)
		for name in MODULES:
			sys.modules.pop(name, None)
		self.addCleanup(lambda: [sys.modules.pop(name, None) for name in MODULES])
		self.setup = importlib.import_module("press_tr.site_setup")
		self.endpoint = importlib.import_module("press_tr.api.site_setup")
		self.hooks = registered_hooks()

	def request(self):
		self.frappe.local.headers = {"Idempotency-Key": REQUEST_NUMBER}
		response = self.endpoint.request_company_site(company_name=COMPANY)
		self.press.commit()
		return response

	def progress(self):
		return self.endpoint.company_site_progress(request_id=REQUEST_NUMBER)

	def run_hooks(self, doctype, doc):
		"""Run the `on_update` hooks of press_tr for `doc`, then commit like a Press request."""
		paths = self.hooks[doctype]["on_update"]
		for path in [paths] if isinstance(paths, str) else paths:
			module, _dot, function = path.rpartition(".")
			if module != "press_tr.site_setup":
				continue
			getattr(importlib.import_module(module), function)(types.SimpleNamespace(**doc), "on_update")
		self.press.commit()

	def press_sets_job(self, job, status):
		"""Press writes the job status with db.set_value. That runs no hook."""
		self.press.jobs[job]["status"] = status

	def press_saves_site(self, site, status):
		"""Press saves the site, for example while it checks the setup wizard."""
		self.press.sites[site]["status"] = status
		self.run_hooks("Site", self.press.sites[site])

	def request_row(self):
		return self.press.committed[self.setup.request_name(TEAM, REQUEST_NUMBER)]

	def test_cc_p189_a_queued_settings_job_does_not_finish_the_setup(self):
		response = self.request()
		site = response["site"]
		[job] = self.press.jobs

		# The answer does not say that the setup finished.
		self.assertEqual(response["status"], "Processing")
		progress = self.progress()
		self.assertEqual(progress["status"], "Processing")
		self.assertEqual(progress["last_step"], "Settings Queued")
		self.assertEqual(progress["current_step"], "Setup Finished")
		self.assertFalse(progress["steps"][-1]["done"])
		self.assertNotIn("site", progress)
		self.assertEqual(self.request_row().settings_job, job)

		# The site is Active, but the settings job still waits in the queue.
		self.press_sets_job(job, "Pending")
		self.run_hooks("Agent Job", self.press.jobs[job])
		self.press_saves_site(site, "Active")
		self.assertEqual(self.progress()["status"], "Processing")
		self.assertEqual(self.request()["status"], "Processing")
		self.assertEqual(self.press.error_logs, [])

	def test_cc_p189_b_finished_job_and_active_site_finish_the_setup(self):
		site = self.request()["site"]
		[job] = self.press.jobs

		# The job succeeds first. The site is not Active yet, so the setup is not finished.
		self.press_sets_job(job, "Success")
		self.press_saves_site(site, "Pending")
		self.assertEqual(self.progress()["status"], "Processing")

		self.press_saves_site(site, "Active")

		progress = self.progress()
		self.assertEqual(progress["status"], "Done")
		self.assertEqual(progress["last_step"], "Setup Finished")
		self.assertTrue(all(step["done"] for step in progress["steps"]))
		self.assertEqual(progress["site"], site)
		self.assertEqual(
			self.request(), {"request_id": REQUEST_NUMBER, "site": site, "status": "Done", "replayed": True}
		)
		self.assertEqual(self.press.error_logs, [])

	def test_cc_p189_c_failed_job_fails_the_setup_and_sends_no_finished_message(self):
		site = self.request()["site"]
		[job] = self.press.jobs

		# The Agent refuses the job. Press saves the job, so the Agent Job hook runs.
		self.press_sets_job(job, "Failure")
		self.run_hooks("Agent Job", self.press.jobs[job])

		row = self.request_row()
		self.assertEqual((row.status, row.last_step), ("Failed", "Settings Queued"))
		[log] = self.press.error_logs
		self.assertEqual(log["reference_doctype"], REQUEST_DOCTYPE)
		self.assertEqual(log["reference_name"], self.setup.request_name(TEAM, REQUEST_NUMBER))
		self.assertIn(job, log["message"])
		self.assertIn("Failure", log["message"])

		# A later Active site does not turn the failed request into a finished one.
		self.press_saves_site(site, "Active")
		progress = self.progress()
		self.assertEqual(progress["status"], "Failed")
		self.assertNotIn("site", progress)
		self.assertFalse(progress["steps"][-1]["done"])
		self.assertTrue(progress["error"])
		self.assertEqual(self.request()["status"], "Failed")
		# No finished message goes to the customer, and the error is logged once.
		self.assertEqual(self.press.sent_mail, [])
		self.assertEqual(len(self.press.error_logs), 1)

	def test_setup_without_initial_settings_waits_only_for_the_active_site(self):
		self.frappe.conf = Row(press_tr_company_site={"group": "bench-cc-p189", "plan": "tr-start"})
		site = self.request()["site"]
		self.assertEqual(self.press.jobs, {})
		self.assertEqual(self.progress()["status"], "Processing")

		self.press_saves_site(site, "Active")
		self.assertEqual(self.progress()["status"], "Done")

	def test_other_agent_jobs_do_not_touch_the_request(self):
		site = self.request()["site"]
		self.run_hooks("Agent Job", Row(name="other", job_type="New Site", site=site, status="Failure"))
		self.assertEqual(self.request_row().status, "Processing")
		self.assertEqual(self.press.error_logs, [])

	def test_hooks_are_registered_for_site_and_agent_job(self):
		self.assertIn("press_tr.site_setup.settle_site_setup", self.hooks["Site"]["on_update"])
		self.assertEqual(self.hooks["Agent Job"]["on_update"], "press_tr.site_setup.settle_settings_job")


if __name__ == "__main__":
	unittest.main()
