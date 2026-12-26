# SPDX-License-Identifier: AGPL-3.0
"""CC-70: the owner of a setup request sees how far the company site setup has come.

The tests call the product endpoints `press_tr.api.site_setup.request_company_site` and
`press_tr.api.site_setup.company_site_progress`. The real team check `team_admin` runs. The
real "PTR Site Setup Request" store runs too, on a small in-memory table.

No bench is needed. `frappe`, Press's team helpers and Werkzeug are stand-ins. A temporary site
provider stands in for Press, so no live site is created. Every test builds its own table, its
own teams and its own provider, so the examples never mix.
"""

import copy
import importlib.util
import sys
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
REQUEST_DOCTYPE = "PTR Site Setup Request"
CSRF = "csrf-cc-70"


class Row(dict):
	__getattr__ = dict.get


def expect(condition: bool, message: str) -> None:
	"""Stop the test when a stand-in gets a call that the product code must never make."""
	if not condition:
		raise AssertionError(message)


class InMemoryTable:
	"""The committed rows of one DocType. Writes count only after commit, like a transaction."""

	def __init__(self, duplicate_error):
		self.committed = {}
		self.pending = None
		self.duplicate_error = duplicate_error

	def _rows(self):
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
		rows = self._rows()
		if name in rows:
			raise self.duplicate_error(name)
		rows[name] = dict(values)

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		expect(doctype == REQUEST_DOCTYPE, doctype)
		row = self._rows().get(name)
		if row is None:
			return None
		return Row({field: row.get(field) for field in fields})

	def set_value(self, doctype, name, values, update_modified=True):
		expect(doctype == REQUEST_DOCTYPE, doctype)
		self._rows()[name].update(values)

	def delete(self, doctype, filters):
		expect(doctype == REQUEST_DOCTYPE, doctype)
		rows = self._rows()
		row = rows.get(filters["name"])
		if row and all(row.get(key) == expected for key, expected in filters.items() if key != "name"):
			del rows[filters["name"]]


class TemporarySiteProvider:
	"""Stands in for Press. It opens no real site. `during_setup` runs while the site opens."""

	def __init__(self):
		self.created = []
		self.during_setup = None

	def create_site(self, *, team, request_id, company_name):
		if self.during_setup:
			self.during_setup()
		site = f"{team}-{len(self.created) + 1}.example.test"
		self.created.append(site)
		return site

	def configure_site(self, *, site, team, request_id, company_name):
		"""The initial settings step of CC-71. The stand-in writes nothing."""


class SetupProgressTest(unittest.TestCase):
	def setUp(self):
		framework = ModuleType("frappe")
		framework.__path__ = []
		framework._ = lambda text, context=None: text
		framework.ValidationError = type("ValidationError", (Exception,), {"http_status_code": 417})
		framework.PermissionError = type("PermissionError", (Exception,), {"http_status_code": 403})
		framework.DoesNotExistError = type(
			"DoesNotExistError", (framework.ValidationError,), {"http_status_code": 404}
		)
		framework.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})

		def throw(message, exception=framework.ValidationError, title=None):
			raise exception(message)

		framework.throw = throw
		framework.whitelist = lambda **kwargs: lambda function: function
		self.table = InMemoryTable(framework.DuplicateEntryError)
		framework.db = SimpleNamespace(
			get_value=self.table.get_value,
			set_value=self.table.set_value,
			delete=self.table.delete,
			commit=self.table.commit,
			rollback=self.table.rollback,
		)

		def get_doc(values):
			def insert(ignore_permissions=False, set_name=None):
				expect(bool(ignore_permissions and set_name), "insert needs ignore_permissions and a name")
				self.table.insert(set_name, {k: v for k, v in values.items() if k != "doctype"})

			expect(values["doctype"] == REQUEST_DOCTYPE, values["doctype"])
			return SimpleNamespace(insert=insert)

		framework.get_doc = get_doc
		framework.form_dict = {}
		framework.session = SimpleNamespace(user="Guest", data={})
		framework.local = SimpleNamespace(team=lambda: self.teams[self.signed_in_team])
		self.headers = {}
		framework.get_request_header = lambda name, default=None: self.headers.get(name, default)
		framework.conf = {}
		self.framework = framework

		date_helpers = ModuleType("frappe.utils")
		date_helpers.now_datetime = datetime.now
		date_helpers.get_datetime = lambda moment: moment
		date_helpers.add_to_date = lambda date, seconds=0: date + timedelta(seconds=seconds)
		werkzeug = ModuleType("werkzeug")
		werkzeug.__path__ = []
		werkzeug_exceptions = ModuleType("werkzeug.exceptions")
		werkzeug_exceptions.ServiceUnavailable = type("ServiceUnavailable", (Exception,), {})

		# Two companies. Each has its own owner. Neither owner belongs to the other team.
		self.teams = {
			"team-a": SimpleNamespace(name="team-a", owner="owner-a@example.test"),
			"team-b": SimpleNamespace(name="team-b", owner="owner-b@example.test"),
		}
		self.signed_in_team = None
		press = ModuleType("press")
		press.__path__ = []
		press_utils = ModuleType("press.utils")
		press_utils.is_team_owner = lambda team: self.teams[team].owner == framework.session.user
		press_utils.is_admin_user = lambda team: False
		deletion = ModuleType("press_tr.press_identity.deletion")

		def human_identity(*, for_update=False):
			if framework.session.user == "Guest":
				throw("Sign in.", framework.PermissionError)

		deletion.human_identity = human_identity

		modules = {
			"frappe": framework,
			"frappe.utils": date_helpers,
			"werkzeug": werkzeug,
			"werkzeug.exceptions": werkzeug_exceptions,
			"press": press,
			"press.utils": press_utils,
			"press_tr.press_identity.deletion": deletion,
		}
		# The packages without their __init__ files: those import the whole bench.
		for package, folder in (
			("press_tr", APP),
			("press_tr.api", APP / "api"),
			("press_tr.press_identity", APP / "press_identity"),
		):
			module = ModuleType(package)
			module.__path__ = [str(folder)]
			modules[package] = module
		stand_ins = patch.dict(sys.modules, modules)
		stand_ins.start()
		self.addCleanup(stand_ins.stop)
		for name in ("press_tr.site_setup", "press_tr.press_identity.customer", "press_tr.api.site_setup"):
			spec = importlib.util.find_spec(name)
			module = importlib.util.module_from_spec(spec)
			sys.modules[name] = module
			spec.loader.exec_module(module)
		self.site_setup = sys.modules["press_tr.site_setup"]
		self.api = sys.modules["press_tr.api.site_setup"]
		self.provider = TemporarySiteProvider()
		# The temporary site provider replaces Press. The endpoint code stays the product code.
		provider = patch.object(self.api, "PressSiteService", lambda: self.provider)
		provider.start()
		self.addCleanup(provider.stop)

	def sign_in(self, team: str):
		self.signed_in_team = team
		self.framework.session = SimpleNamespace(user=self.teams[team].owner, data={"csrf_token": CSRF})
		self.headers = {"X-Frappe-CSRF-Token": CSRF}

	def request_site(self, request_id: str, company_name: str) -> dict:
		self.framework.form_dict = {"company_name": company_name}
		self.headers = {**self.headers, "Idempotency-Key": request_id}
		return self.api.request_company_site(company_name=company_name)

	def finish_setup(self, team: str, request_id: str) -> None:
		"""CC-P189: the Press hooks end the request after the settings job and the Active site."""
		name = self.site_setup.request_name(team, request_id)
		self.assertTrue(self.site_setup.SetupRequests().settle(name, "Done"))
		self.table.commit()

	def progress(self, request_id) -> dict:
		self.framework.form_dict = {"request_id": request_id}
		return self.api.company_site_progress(request_id=request_id)

	def test_cc_70_a_owner_sees_the_current_step_of_a_request_in_preparation(self):
		self.sign_in("team-a")
		request_id = str(uuid.uuid4())
		seen = []
		# While the site opens, the request is still in preparation. The owner asks for its progress.
		self.provider.during_setup = lambda: seen.append(self.progress(request_id))
		self.request_site(request_id, "Örnek Gıda A.Ş.")

		in_preparation = seen[0]
		self.assertEqual(in_preparation["request_id"], request_id)
		self.assertEqual(in_preparation["status"], "Processing")
		self.assertEqual(in_preparation["last_step"], "Request Saved")
		self.assertEqual(in_preparation["current_step"], "Site Ordered")
		self.assertEqual((in_preparation["step"], in_preparation["step_count"]), (2, 4))
		self.assertEqual(
			[(step["name"], step["done"]) for step in in_preparation["steps"]],
			[
				("Request Saved", True),
				("Site Ordered", False),
				("Settings Queued", False),
				("Setup Finished", False),
			],
		)
		self.assertNotIn("site", in_preparation)

		# CC-P189: the settings job is only queued. The request is not finished yet.
		queued = self.progress(request_id)
		self.assertEqual((queued["status"], queued["last_step"]), ("Processing", "Settings Queued"))
		self.assertNotIn("site", queued)

		self.finish_setup("team-a", request_id)
		finished = self.progress(request_id)
		self.assertEqual(finished["status"], "Done")
		self.assertEqual(finished["last_step"], "Setup Finished")
		self.assertEqual(finished["current_step"], "Setup Finished")
		self.assertEqual(finished["step"], 4)
		self.assertEqual(finished["site"], self.provider.created[0])

	def test_cc_70_a_the_last_successful_step_is_kept_when_setup_stops(self):
		self.sign_in("team-a")
		request_id = str(uuid.uuid4())
		stopped = RuntimeError("the worker stopped")
		with patch.object(self.site_setup.SetupRequests, "queue_settings", side_effect=stopped):
			with self.assertRaises(RuntimeError):
				self.request_site(request_id, "Örnek Gıda A.Ş.")
		# The site was ordered before the worker stopped. That step is saved and stays saved.
		self.table.rollback()
		progress = self.progress(request_id)
		self.assertEqual(progress["status"], "Processing")
		self.assertEqual(progress["last_step"], "Site Ordered")
		self.assertEqual(progress["current_step"], "Settings Queued")
		self.assertEqual(progress["step"], 3)

	def test_cc_70_b_request_number_of_another_company_shares_no_setup_details(self):
		self.sign_in("team-b")
		foreign_id = str(uuid.uuid4())
		self.request_site(foreign_id, "Başka Şirket Ltd.")
		self.finish_setup("team-b", foreign_id)
		foreign_site = self.provider.created[0]

		self.sign_in("team-a")
		unknown_id = str(uuid.uuid4())
		errors = []
		for request_id in (foreign_id, unknown_id):
			with self.assertRaises(self.framework.DoesNotExistError) as raised:
				self.progress(request_id)
			errors.append(str(raised.exception))
		# A foreign number and a number that never existed get the same answer.
		self.assertEqual(errors[0], errors[1])
		for detail in (foreign_id, foreign_site, "team-b", "Başka Şirket", "Done", "Setup Finished"):
			self.assertNotIn(detail, errors[0])

		# The owner of team B still sees the own request.
		self.sign_in("team-b")
		self.assertEqual(self.progress(foreign_id)["site"], foreign_site)

	def test_saving_a_step_keeps_the_site_written_by_the_setup_service(self):
		self.sign_in("team-a")
		# Press writes the new site in the same transaction. Saving the step must not roll it back.
		self.provider.during_setup = lambda: self.table.insert("press-site-row", {"written_by": "press"})
		self.request_site(str(uuid.uuid4()), "Örnek Gıda A.Ş.")
		self.table.rollback()
		self.assertIn("press-site-row", self.table.committed)

	def test_progress_needs_a_signed_in_team_owner(self):
		self.sign_in("team-a")
		request_id = str(uuid.uuid4())
		self.request_site(request_id, "Örnek Gıda A.Ş.")
		self.framework.session = SimpleNamespace(user="Guest", data={})
		with self.assertRaises(self.framework.PermissionError):
			self.progress(request_id)
		# A request without the CSRF token is refused too.
		self.sign_in("team-a")
		self.headers = {}
		with self.assertRaises(self.framework.PermissionError):
			self.progress(request_id)

	def test_progress_refuses_extra_fields_and_bad_numbers(self):
		self.sign_in("team-a")
		self.framework.form_dict = {"request_id": str(uuid.uuid4()), "team": "team-b"}
		with self.assertRaises(self.framework.PermissionError):
			self.api.company_site_progress(request_id=self.framework.form_dict["request_id"])
		for bad in ("", "not-a-number", None, str(uuid.uuid4()).upper()):
			with self.subTest(bad=bad), self.assertRaises(self.framework.DoesNotExistError):
				self.progress(bad)


if __name__ == "__main__":
	unittest.main()
