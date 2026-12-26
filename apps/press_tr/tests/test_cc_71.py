# SPDX-License-Identifier: AGPL-3.0
"""CC-71: an interrupted company site setup resumes from the step that failed.

The setup has two steps. First Press opens the site. Then the initial site settings are written.
Each finished step is committed on the "PTR Site Setup Request" row, so a retry skips it.

The test calls the Press endpoint `press_tr.api.site_setup.request_company_site`, as the panel
does. A temporary site provider stands for Press, so no live site is created. A small in-memory
table stands for MariaDB. Every test builds its own table and provider, so the two examples
never share data. The tests replace `frappe` with a small stand-in and run with plain `unittest`.

Run: python3.14 -B -m unittest apps/press_tr/tests/test_cc_71.py -v
"""

import importlib
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

PRESS_TR = Path(__file__).resolve().parents[1]
REQUEST_DOCTYPE = "PTR Site Setup Request"
REQUEST_NUMBER = "3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b"
TEAM = "team-cc-71"
COMPANY = "Acme Software"
SITE = "acme-yazilim.example.test"
MODULES = ("press_tr.site_setup", "press_tr.api.site_setup")


class Row(dict):
	__getattr__ = dict.get


class ValidationError(Exception):
	http_status_code = 417


class DuplicateEntryError(Exception):
	pass


class DoesNotExistError(ValidationError):
	http_status_code = 404


class SetupTable:
	"""The request table. Only committed rows survive a rollback, like a database transaction."""

	def __init__(self):
		self.committed: dict[str, Row] = {}
		self.rows: dict[str, Row] = {}

	def insert(self, name, values):
		if name in self.rows:
			raise DuplicateEntryError(name)
		self.rows[name] = Row(values)

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		if doctype != REQUEST_DOCTYPE or not as_dict:
			raise AssertionError("The table reads only setup requests as dicts.")
		row = self.rows.get(name)
		return Row({field: row.get(field) for field in fields}) if row else None

	def set_value(self, doctype, name, values, update_modified=True):
		self.rows[name].update(values)

	def delete(self, doctype, filters):
		row = self.rows.get(filters["name"])
		if row and all(row.get(field) == expected for field, expected in filters.items() if field != "name"):
			del self.rows[filters["name"]]

	def commit(self):
		self.committed = {name: Row(row) for name, row in self.rows.items()}

	def rollback(self):
		self.rows = {name: Row(row) for name, row in self.committed.items()}


class TemporarySiteProvider:
	"""Stands for Press. It records each step it runs and can fail a step once."""

	def __init__(self, fail_once=None):
		self.fail_once = fail_once
		self.steps = []

	def _run(self, step):
		self.steps.append(step)
		if self.fail_once == step:
			self.fail_once = None
			raise RuntimeError(f"{step} failed")

	def create_site(self, *, team, request_id, company_name):
		self._run("site")
		return SITE

	def configure_site(self, *, site, team, request_id, company_name):
		if site != SITE:
			raise AssertionError(f"Unexpected site {site}.")
		self._run("settings")


class Clock:
	"""Monotonic time that moves only when the code sleeps, so a 30 second wait ends at once."""

	def __init__(self):
		self.now = 0.0

	def monotonic(self):
		return self.now

	def sleep(self, seconds):
		self.now += seconds


def fake_frappe(table):
	frappe = types.ModuleType("frappe")
	frappe.ValidationError = ValidationError
	frappe.DuplicateEntryError = DuplicateEntryError
	frappe.DoesNotExistError = DoesNotExistError
	frappe.conf = Row()
	frappe.local = types.SimpleNamespace(headers={}, team_name=TEAM)
	frappe.whitelist = lambda **kwargs: lambda function: function
	frappe._ = lambda text, context=None: text

	def throw(message, exc=ValidationError):
		raise exc(message)

	class Doc:
		def __init__(self, values):
			self.values = dict(values)

		def insert(self, ignore_permissions=False, set_name=None):
			table.insert(
				set_name, {key: field_value for key, field_value in self.values.items() if key != "doctype"}
			)
			return self

	frappe.throw = throw
	frappe.get_doc = Doc
	frappe.get_request_header = lambda name: frappe.local.headers.get(name)
	frappe.db = table
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = datetime.now
	frappe_utils.get_datetime = lambda moment: moment
	frappe_utils.add_to_date = lambda moment, seconds=0: moment + timedelta(seconds=seconds)
	return frappe, frappe_utils


class InterruptedSetupTest(unittest.TestCase):
	def setUp(self):
		self.table = SetupTable()
		self.provider = TemporarySiteProvider()
		frappe, frappe_utils = fake_frappe(self.table)
		self.frappe = frappe
		exceptions = types.ModuleType("werkzeug.exceptions")
		exceptions.ServiceUnavailable = type("ServiceUnavailable", (Exception,), {"code": 503})
		customer = types.ModuleType("press_tr.press_identity.customer")
		customer.team_admin = lambda allowed_fields: Row(name=frappe.local.team_name)
		api_package = types.ModuleType("press_tr.api")
		api_package.__path__ = [str(PRESS_TR / "press_tr" / "api")]
		modules = patch.dict(
			sys.modules,
			{
				"frappe": frappe,
				"frappe.utils": frappe_utils,
				"werkzeug": types.ModuleType("werkzeug"),
				"werkzeug.exceptions": exceptions,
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
		self.clock = Clock()
		for target, replacements in (
			(self.endpoint, {"PressSiteService": lambda: self.provider}),
			(self.setup, {"time": self.clock}),
		):
			patcher = patch.multiple(target, **replacements)
			patcher.start()
			self.addCleanup(patcher.stop)

	def call(self):
		self.frappe.local.headers = {"Idempotency-Key": REQUEST_NUMBER}
		return self.endpoint.request_company_site(company_name=COMPANY)

	def seed(self, *, site, lock_seconds):
		"""A request row as an earlier setup left it, committed to the table."""
		name = self.setup.request_name(TEAM, REQUEST_NUMBER)
		self.table.rows[name] = Row(
			team=TEAM,
			request_id=REQUEST_NUMBER,
			company_name=COMPANY,
			status="Processing",
			attempt_id="earlier-attempt",
			lock_expires_at=datetime.now() + timedelta(seconds=lock_seconds),
			site=site,
		)
		self.table.commit()
		return name

	def test_cc_71_a_site_ready_and_settings_missing_runs_only_the_settings_step(self):
		# The site step finished earlier. The settings step stopped midway and its lock ran out.
		name = self.seed(site=SITE, lock_seconds=-1)

		response = self.call()

		self.assertEqual(self.provider.steps, ["settings"])
		self.assertEqual(
			response, {"request_id": REQUEST_NUMBER, "site": SITE, "status": "Processing", "replayed": False}
		)
		row = self.table.committed[name]
		# CC-P189: the settings job is queued. The Press hooks end the request later.
		self.assertEqual((row.status, row.site, row.last_step), ("Processing", SITE, "Settings Queued"))
		# The queued setup is not run again.
		self.assertEqual(self.call()["replayed"], True)
		self.assertEqual(self.provider.steps, ["settings"])

	def test_cc_71_b_setup_still_running_starts_no_second_setup(self):
		# Another request holds the setup now. One example has no site yet, one waits for settings.
		for site in (None, SITE):
			with self.subTest(site=site):
				self.table.rows.clear()
				name = self.seed(site=site, lock_seconds=self.setup.LOCK_SECONDS)

				with self.assertRaises(self.setup.SiteSetupInProgressError) as busy:
					self.call()

				self.assertEqual(busy.exception.http_status_code, 409)
				self.assertEqual(self.provider.steps, [])
				row = self.table.committed[name]
				self.assertEqual(
					(row.status, row.site, row.attempt_id), ("Processing", site, "earlier-attempt")
				)

	def test_failed_settings_step_keeps_the_site_and_the_retry_resumes(self):
		self.provider.fail_once = "settings"
		with self.assertRaises(RuntimeError):
			self.call()
		[row] = self.table.committed.values()
		# The site step is marked as done. The retry may take the request over at once.
		self.assertEqual((row.status, row.site), ("Processing", SITE))
		self.assertLessEqual(row.lock_expires_at, datetime.now())

		self.assertEqual(self.call()["site"], SITE)
		self.assertEqual(self.provider.steps, ["site", "settings", "settings"])
		[row] = self.table.committed.values()
		self.assertEqual((row.status, row.last_step), ("Processing", "Settings Queued"))

	def test_failed_site_step_frees_the_number_for_a_full_retry(self):
		self.provider.fail_once = "site"
		with self.assertRaises(RuntimeError):
			self.call()
		self.assertEqual(self.table.committed, {})
		self.assertEqual(self.call()["site"], SITE)
		self.assertEqual(self.provider.steps, ["site", "site", "settings"])

	def test_press_service_writes_the_initial_settings_of_the_site(self):
		written = []
		site_doc = types.SimpleNamespace(update_site_config=written.append)
		self.frappe.get_doc = lambda doctype, name: site_doc if (doctype, name) == ("Site", SITE) else None
		self.frappe.conf = Row(
			press_tr_company_site={
				"group": "bench-1",
				"plan": "tr-start",
				"site_config": {"identity_brand_name": "Atonota"},
			}
		)
		self.setup.PressSiteService().configure_site(
			site=SITE, team=TEAM, request_id=REQUEST_NUMBER, company_name=COMPANY
		)
		self.assertEqual(written, [{"identity_brand_name": "Atonota"}])

	def test_press_service_without_initial_settings_writes_nothing(self):
		self.frappe.get_doc = lambda *args: self.fail("No site settings are configured.")
		self.frappe.conf = Row(press_tr_company_site={"group": "bench-1", "plan": "tr-start"})
		self.setup.PressSiteService().configure_site(
			site=SITE, team=TEAM, request_id=REQUEST_NUMBER, company_name=COMPANY
		)


if __name__ == "__main__":
	unittest.main()
