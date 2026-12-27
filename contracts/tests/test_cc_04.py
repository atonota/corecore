# SPDX-License-Identifier: MIT
"""CC-04: one setup request opens one company site (contracts/idempotency.md, sections 4 to 6).

The test calls the Press endpoint `press_tr.api.site_setup.request_company_site`, as the panel does.
A fake setup service stands for Press: request K1 returns site S1. A small in-memory database
stands for MariaDB. It refuses a second row with the same name, like the primary key does, and
`for_update` holds a row lock until commit or rollback. No Frappe bench is needed.

Run: python3.14 -B -m unittest discover -s contracts/tests -p test_cc_04.py -v
"""

import importlib
import sys
import threading
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PRESS_TR = ROOT / "apps" / "press_tr"

K1 = "3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b"
K2 = "6a1d0c2b-7e3f-4a5b-8c9d-0e1f2a3b4c5d"
S1 = "acme-s1.example.test"
TEAM, OTHER_TEAM = "team-acme", "team-other"
REQUEST_DOCTYPE = "PTR Site Setup Request"


class Row(dict):
	__getattr__ = dict.get


class ValidationError(Exception):
	http_status_code = 417


class DoesNotExistError(ValidationError):
	http_status_code = 404


class PermissionError_(Exception):
	http_status_code = 403


class DuplicateEntryError(Exception):
	pass


class ServiceUnavailable(Exception):
	code = 503


class Database:
	"""Rows by name. A duplicate name is refused. `for_update` locks until commit or rollback."""

	def __init__(self):
		self.rows: dict[str, Row] = {}
		self.committed: dict[str, Row] = {}
		self.commits = 0
		self._mutex = threading.Lock()
		self._row_lock = threading.Lock()
		self._holder = threading.local()

	def insert(self, name, values):
		with self._mutex:
			if name in self.rows:
				raise DuplicateEntryError(name)
			self.rows[name] = Row(values, name=name)

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		if not (doctype == REQUEST_DOCTYPE and as_dict):
			raise AssertionError("The fake database reads only setup requests as dicts.")
		if for_update and not getattr(self._holder, "locked", False):
			self._row_lock.acquire()
			self._holder.locked = True
		with self._mutex:
			row = self.rows.get(name)
			return Row({field: row.get(field) for field in fields}) if row else None

	def set_value(self, doctype, name, values, update_modified=True):
		with self._mutex:
			self.rows[name].update(values)

	def delete(self, doctype, filters):
		with self._mutex:
			row = self.rows.get(filters["name"])
			if row and all(row.get(field) == expected for field, expected in filters.items() if field != "name"):
				del self.rows[filters["name"]]

	def _release(self):
		if getattr(self._holder, "locked", False):
			self._holder.locked = False
			self._row_lock.release()

	def commit(self):
		with self._mutex:
			self.committed = {name: Row(row) for name, row in self.rows.items()}
			self.commits += 1
		self._release()

	def rollback(self):
		self._release()


class FakeSetupService:
	"""Stands for Press. Request K1 returns site S1. It records every call."""

	def __init__(self, db, delay=0.0, fail_once=False):
		self.db = db
		self.delay = delay
		self.fail_once = fail_once
		self.calls = []
		self.committed_before_site = []
		self.configured = []

	def create_site(self, *, team, request_id, company_name):
		# The request number must be committed before the site opens.
		self.committed_before_site.append(
			any(row.request_id == request_id and row.team == team for row in self.db.committed.values())
		)
		self.calls.append((team, request_id, company_name))
		time.sleep(self.delay)
		if self.fail_once:
			self.fail_once = False
			raise RuntimeError("setup failed")
		return S1 if request_id == K1 else f"site-{len(self.calls)}.example.test"

	def configure_site(self, *, site, team, request_id, company_name):
		# CC-71: the initial settings step. It records the site it configured.
		self.configured.append(site)


def fake_frappe(db):
	frappe = types.ModuleType("frappe")
	frappe.ValidationError = ValidationError
	frappe.DoesNotExistError = DoesNotExistError
	frappe.PermissionError = PermissionError_
	frappe.DuplicateEntryError = DuplicateEntryError
	frappe.conf = Row()
	frappe.local = threading.local()
	frappe.whitelist = lambda **kwargs: (lambda function: function)
	frappe._ = lambda text, context=None: text

	def throw(message, exc=ValidationError):
		raise exc(message)

	class Doc:
		def __init__(self, values):
			self.values = dict(values)

		def insert(self, ignore_permissions=False, set_name=None):
			if not (ignore_permissions and set_name):
				raise AssertionError("The endpoint must insert with ignore_permissions and a fixed name.")
			db.insert(set_name, {field: field_value for field, field_value in self.values.items() if field != "doctype"})
			return self

	frappe.throw = throw
	frappe.get_doc = Doc
	frappe.get_request_header = lambda name: getattr(frappe.local, "headers", {}).get(name)
	frappe.db = db
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = datetime.now
	frappe_utils.get_datetime = lambda moment: moment
	frappe_utils.add_to_date = lambda moment, seconds=0: moment + timedelta(seconds=seconds)
	frappe.utils = frappe_utils
	return frappe, frappe_utils


class CompanySiteEndpointTest(unittest.TestCase):
	def setUp(self):
		self.db = Database()
		frappe, frappe_utils = fake_frappe(self.db)
		self.frappe = frappe
		self.service = FakeSetupService(self.db)
		werkzeug = types.ModuleType("werkzeug")
		exceptions = types.ModuleType("werkzeug.exceptions")
		exceptions.ServiceUnavailable = ServiceUnavailable
		customer = types.ModuleType("press_tr.press_identity.customer")
		self.admin_calls = []

		def team_admin(allowed_fields):
			# The real check reads the session, the CSRF token and the team role.
			self.admin_calls.append(set(allowed_fields))
			team = getattr(frappe.local, "team_name", None)
			if team is None:
				raise PermissionError_("Only the team owner or an admin can do this.")
			return Row(name=team)

		customer.team_admin = team_admin
		# The package file of press_tr.api imports the whole Press login layer. Load only the endpoint.
		api_package = types.ModuleType("press_tr.api")
		api_package.__path__ = [str(PRESS_TR / "press_tr" / "api")]
		modules = {
			"press_tr.api": api_package,
			"frappe": frappe,
			"frappe.utils": frappe_utils,
			"werkzeug": werkzeug,
			"werkzeug.exceptions": exceptions,
			"press_tr.press_identity.customer": customer,
		}
		self.modules = patch.dict(sys.modules, modules)
		self.modules.start()
		self.addCleanup(self.modules.stop)
		path = patch.object(sys, "path", [str(PRESS_TR), *sys.path])
		path.start()
		self.addCleanup(path.stop)
		for name in ("press_tr.site_setup", "press_tr.api.site_setup"):
			sys.modules.pop(name, None)
		self.addCleanup(lambda: [sys.modules.pop(name, None) for name in ("press_tr.site_setup", "press_tr.api.site_setup")])
		self.setup_module = importlib.import_module("press_tr.site_setup")
		self.endpoint = importlib.import_module("press_tr.api.site_setup")
		self.press_service = patch.object(self.endpoint, "PressSiteService", lambda: self.service)
		self.press_service.start()
		self.addCleanup(self.press_service.stop)
		patch.object(self.setup_module, "POLL_SECONDS", 0.05).start()
		self.addCleanup(patch.stopall)

	def call(self, key, company_name, team=TEAM):
		self.frappe.local.headers = {"Idempotency-Key": key} if key else {}
		self.frappe.local.team_name = team
		return self.endpoint.request_company_site(company_name=company_name)

	def test_cc_04_a_two_parallel_requests_with_one_number_show_one_site(self):
		self.service.delay = 0.3
		start = threading.Barrier(2)
		results, errors = [], []

		def send():
			start.wait()
			try:
				results.append(self.call(K1, "Acme Yazılım"))
			except Exception as error:
				errors.append(error)

		threads = [threading.Thread(target=send) for _ in range(2)]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(10)

		self.assertEqual(errors, [])
		self.assertEqual([response["site"] for response in results], [S1, S1])
		self.assertEqual(sorted(response["replayed"] for response in results), [False, True])
		self.assertEqual(self.service.calls, [(TEAM, K1, "Acme Yazılım")])
		self.assertEqual(self.service.committed_before_site, [True])
		[row] = self.db.committed.values()
		# CC-P189: the settings job is only queued, so the request still runs.
		self.assertEqual((row.team, row.request_id, row.status, row.site), (TEAM, K1, "Processing", S1))
		self.assertEqual(self.admin_calls, [{"company_name"}, {"company_name"}])

	def test_cc_04_b_same_number_with_another_company_name_is_refused(self):
		first = self.call(K1, "Acme Yazılım")
		with self.assertRaises(self.setup_module.SiteSetupKeyReusedError) as refused:
			self.call(K1, "Beta Lojistik")

		self.assertEqual(refused.exception.http_status_code, 422)
		self.assertEqual(first, {"request_id": K1, "site": S1, "status": "Processing", "replayed": False})
		self.assertEqual(len(self.service.calls), 1)
		[row] = self.db.rows.values()
		self.assertEqual((row.company_name, row.site), ("Acme Yazılım", S1))

	def test_repeat_after_the_first_site_returns_the_first_result(self):
		self.call(K1, "Acme Yazılım")
		self.assertEqual(
			self.call(K1, "  Acme   Yazılım "),
			{"request_id": K1, "site": S1, "status": "Processing", "replayed": True},
		)
		self.assertEqual(len(self.service.calls), 1)

	def test_the_number_is_bound_to_the_team(self):
		self.call(K1, "Acme Yazılım")
		self.call(K1, "Acme Yazılım", team=OTHER_TEAM)
		self.assertEqual([call[0] for call in self.service.calls], [TEAM, OTHER_TEAM])
		self.assertEqual(len(self.db.rows), 2)

	def test_failed_setup_frees_the_number_for_a_retry(self):
		self.service.fail_once = True
		with self.assertRaises(RuntimeError):
			self.call(K1, "Acme Yazılım")
		self.assertEqual(self.db.rows, {})
		self.assertEqual(self.call(K1, "Acme Yazılım")["site"], S1)
		self.assertEqual(len(self.service.calls), 2)

	def test_missing_or_malformed_number_opens_no_site(self):
		for key in (None, "K1", K1.upper()):
			with self.subTest(key=key), self.assertRaises(self.setup_module.SiteSetupKeyMissingError):
				self.call(key, "Acme Yazılım")
		self.assertEqual(self.service.calls, [])
		self.assertEqual(self.db.rows, {})

	def test_caller_without_team_admin_role_opens_no_site(self):
		with self.assertRaises(PermissionError_):
			self.call(K1, "Acme Yazılım", team=None)
		self.assertEqual(self.service.calls, [])
		self.assertEqual(self.db.rows, {})

	def test_waiting_request_gets_409_while_the_first_still_runs(self):
		self.service.delay = 0.5
		patch.object(self.setup_module, "WAIT_SECONDS", 0.1).start()
		first = threading.Thread(target=self.call, args=(K1, "Acme Yazılım"))
		first.start()
		time.sleep(0.1)
		try:
			with self.assertRaises(self.setup_module.SiteSetupInProgressError) as busy:
				self.endpoint.CompanySiteSetup(
					self.setup_module.SetupRequests(), self.service, wait_seconds=0.1
				).request_site(team=TEAM, request_id=K1, company_name="Acme Yazılım")
			self.assertEqual(busy.exception.http_status_code, 409)
		finally:
			first.join(5)
		self.assertEqual(len(self.service.calls), 1)

	def test_press_service_names_the_site_from_the_request_number(self):
		sites = []
		press_site = types.ModuleType("press.api.site")
		press_site.new = lambda site: sites.append(site) or {"site": f"{site['name']}.example.test"}
		self.frappe.conf = Row(press_tr_company_site={"group": "bench-1", "plan": "tr-start", "apps": ["frappe"]})
		with patch.dict(sys.modules, {"press": types.ModuleType("press"), "press.api": types.ModuleType("press.api"), "press.api.site": press_site}):
			service = self.setup_module.PressSiteService()
			first = service.create_site(team=TEAM, request_id=K1, company_name="Çağrı İşleri")
			again = service.create_site(team=TEAM, request_id=K1, company_name="Çağrı İşleri")
		self.assertEqual(first, again)
		self.assertRegex(sites[0]["name"], r"^cagri-isleri-[0-9a-f]{8}$")
		self.assertEqual((sites[0]["group"], sites[0]["plan"]), ("bench-1", "tr-start"))

	def test_press_service_without_setup_opens_no_site(self):
		with self.assertRaises(ServiceUnavailable):
			self.setup_module.PressSiteService().create_site(team=TEAM, request_id=K2, company_name="Acme")


if __name__ == "__main__":
	unittest.main()
