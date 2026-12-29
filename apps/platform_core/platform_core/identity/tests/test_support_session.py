"""Tenant side of the consented support session (G-18, O-65), with isolated framework doubles.

Run: python3 -B -m unittest discover -s apps/platform_core/platform_core/identity/tests
-p test_support_session.py
"""

import csv
import importlib.util
import io
import json
import re
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

MODULE = Path(__file__).resolve().parents[1] / "support_session.py"
TURKISH_CATALOG = Path(__file__).resolve().parents[2] / "translations" / "tr.csv"
SITE = "tenant.example.test"
SUPPORT_USER = "support-session@platform.invalid"
SESSION_KEY = "k" * 43
TICKET = "t" * 43
OPERATOR_ISSUER = "https://id.example.test/realms/platform"
OPERATOR_SUBJECT = "00000000-0000-4000-8000-000000000229"
KEYCLOAK_SID = "00000000-0000-4000-8000-0000000051d1"


class FakeCache:
	def __init__(self):
		self.values = {}
		self.lifetimes = {}

	def set_value(self, key, cached_value, expires_in_sec=None):
		self.values[key] = cached_value
		self.lifetimes[key] = expires_in_sec

	def get_value(self, key, *, use_local_cache=True):
		return self.values.get(key)

	def delete_value(self, key):
		self.values.pop(key, None)


class FakeResponse(io.BytesIO):
	def __init__(self, payload, status=200):
		super().__init__(json.dumps(payload).encode())
		self.status = status

	def __enter__(self):
		return self

	def __exit__(self, *args):
		self.close()


class TenantSupportSessionTest(unittest.TestCase):
	def setUp(self):
		self.clock = [1_000_000.0]
		framework = ModuleType("frappe")
		framework._ = lambda text, context=None: text
		framework.PermissionError = PermissionError
		framework.conf = {
			"support_press_url": "https://press.internal.test",
			"support_session_user": SUPPORT_USER,
			"support_session_records": {"consent-1": {"doctype": "ToDo", "name": "TASK-1"}},
		}
		framework.cache = FakeCache()
		framework.logger = Mock()
		framework.session = SimpleNamespace(user="Guest", sid="Guest")
		framework.local = SimpleNamespace(site=SITE, request=SimpleNamespace(path="/app", method="GET"))

		def login_as(user):
			framework.session.user = user
			framework.session.sid = "sid-1"

		framework.local.login_manager = SimpleNamespace(login_as=Mock(side_effect=login_as))
		framework.get_roles = Mock(return_value=["PLT Support Session"])
		framework.get_request_header = Mock(return_value=None)
		self.session_records = {}
		self._record_seq = 0

		def get_doc(payload):
			self._record_seq += 1
			record_name = f"plt-sup-{self._record_seq}"
			stored = dict(payload, name=record_name)

			def insert_record():
				self.session_records[record_name] = dict(stored)
				return doc

			doc = SimpleNamespace(**stored)
			doc.is_new = lambda: record_name not in self.session_records
			doc.insert = insert_record
			doc.db_insert = insert_record
			return doc

		def db_get_value(doctype, target, fieldname=None, order_by=None, for_update=False):
			if (doctype, fieldname) == ("Sessions", "user"):
				return framework.session.user if target["sid"] == framework.session.sid else None
			if doctype == "User":
				return self.user_enabled
			if doctype == "PLT Support Session":
				return self.session_records.get(target, {}).get(fieldname)
			return None

		def db_set_value(doctype, target, fieldname, assigned, **_unused):
			if doctype == "PLT Support Session" and target in self.session_records:
				self.session_records[target][fieldname] = assigned

		self.user_enabled = 1
		framework.flags = SimpleNamespace()
		framework.get_doc = Mock(side_effect=get_doc)
		framework.db = SimpleNamespace(
			get_value=Mock(side_effect=db_get_value),
			set_value=Mock(side_effect=db_set_value),
			# Like Frappe: `Sessions` has no `name` column, so `exists` never finds a session.
			exists=Mock(side_effect=lambda doctype, target: doctype != "Sessions" and target in self.session_records),
			commit=Mock(),
		)

		def throw(message, exception):
			raise exception(message)

		framework.throw = throw
		sessions = ModuleType("frappe.sessions")
		sessions.delete_session = Mock()
		self.framework, self.sessions = framework, sessions
		self.press = Mock(side_effect=self.press_reply)
		self.replies = {}
		modules = patch.dict(sys.modules, {"frappe": framework, "frappe.sessions": sessions})
		modules.start()
		# Loaded again below, so that it uses the same framework double.
		sys.modules.pop("platform_core.identity.sign_in_turn", None)
		self.addCleanup(modules.stop)
		spec = importlib.util.spec_from_file_location("isolated_support_session", MODULE)
		self.module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.module)
		self.module._OPENER = SimpleNamespace(open=self.press)
		self.module.time = SimpleNamespace(time=lambda: self.clock[0])
		self.module._is_audit_report_approved = lambda: False

	def press_reply(self, request, timeout=None):
		method = request.full_url.rsplit("/", 1)[-1]
		self.requests = [*getattr(self, "requests", []), (method, json.loads(request.data))]
		reply = self.replies.get(method)
		if isinstance(reply, Exception):
			raise reply
		return FakeResponse({"message": reply})

	def allow_redeem(self, **changes):
		reply = {
			"consent": "consent-1",
			"consent_version": 1,
			"operator_issuer": OPERATOR_ISSUER,
			"operator_subject": OPERATOR_SUBJECT,
			"keycloak_session_id": KEYCLOAK_SID,
			"site": SITE,
			"expires_in": 3600,
			"session_key": SESSION_KEY,
		}
		reply.update(changes)
		self.replies["press_tr.api.support.redeem_tenant_session"] = reply

	def allow_check(self, **changes):
		reply = {"consent": "consent-1", "expires_in": 1800}
		reply.update(changes)
		self.replies["press_tr.api.support.check_tenant_session"] = reply

	def deny(self, method, headers=None):
		self.replies["press_tr.api.support." + method] = HTTPError(
			"https://press.internal.test", 403, "Forbidden", headers or {}, io.BytesIO(b"{}")
		)

	def start(self):
		self.allow_redeem()
		return self.module.start(TICKET)

	def next_request(self, path="/api/resource/ToDo/TASK-1", method="GET"):
		self.framework.local.request = SimpleNamespace(path=path, method=method)
		return self.module.check_request()

	def test_minute_nine_allows_only_the_approved_record_for_read(self):
		self.allow_redeem(expires_in=600)
		self.module.start(TICKET)
		self.clock[0] += 540
		self.allow_check(expires_in=60)
		self.assertIsNone(self.next_request())
		with self.assertRaises(PermissionError):
			self.next_request("/api/resource/ToDo/TASK-2")
		with self.assertRaises(PermissionError):
			self.next_request(method="PUT")
		with self.assertRaises(PermissionError):
			self.next_request("/api/resource/ToDo")
		self.framework.conf["support_session_records"].clear()
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_not_called()

	REPORT_PATH = "/api/method/platform_core.api.access.list_operator_audit_records"

	def approve_report(self, approved: bool) -> None:
		"""The tenant administrator's approval. `test_cc_p361_approval.py` tests its own rules."""
		self.module._is_audit_report_approved = lambda: approved

	def test_the_administrators_approval_opens_only_the_access_report(self):
		"""CC-P361: the approval opens the report endpoint in a view session and nothing else."""
		query = {"record_type": "Activity Log", "start": "20", "cmd": self.REPORT_PATH.rsplit("/", 1)[-1]}
		self.approve_report(False)
		self.start()
		self.allow_check()

		self.framework.form_dict = dict(query)
		with self.assertRaises(PermissionError):
			self.next_request(path=self.REPORT_PATH)

		self.approve_report(True)
		self.next_request(path=self.REPORT_PATH)

		refused = {
			"other method": {"path": self.REPORT_PATH, "method": "POST"},
			"other endpoint": {"path": "/api/method/platform_core.api.access.list_audit_records"},
			"export": {"path": "/api/method/platform_core.api.access.export_audit_records"},
			"path suffix": {"path": self.REPORT_PATH + "/x"},
			"other version": {"path": self.REPORT_PATH.replace("/api/", "/api/v2/")},
			"list of records": {"path": "/api/resource/Activity Log"},
			"other record": {"path": "/api/resource/ToDo/TASK-2"},
		}
		for form_fields in (dict(query), {}):
			self.framework.form_dict = form_fields
			for label, request in refused.items():
				with self.subTest(refused=label), self.assertRaises(PermissionError):
					self.next_request(**request)
		for extra in ({"user": "a@example.test"}, {"cmd": "frappe.client.get_list"}, {"cmd": None}):
			self.framework.form_dict = {**query, **extra}
			with self.subTest(extra=extra), self.assertRaises(PermissionError):
				self.next_request(path=self.REPORT_PATH)

		# The record of the consent still opens, and still takes no query.
		self.framework.form_dict = {}
		self.next_request()

		# The administrator takes the approval back while the session is open.
		self.approve_report(False)
		self.framework.form_dict = dict(query)
		with self.assertRaises(PermissionError):
			self.next_request(path=self.REPORT_PATH)

	def test_a_consent_without_records_opens_a_session_for_the_approved_report_only(self):
		self.framework.conf["support_session_records"] = {}
		self.approve_report(False)
		with self.assertRaises(PermissionError):
			self.start()

		self.approve_report(True)
		self.start()
		self.assertEqual(self.session_records["plt-sup-1"]["scope"], "Access Audit Report/kvkk")
		self.allow_check()
		self.framework.form_dict = {"record_type": "Version"}
		self.next_request(path=self.REPORT_PATH)
		self.framework.form_dict = {}
		for path in ("/api/resource/ToDo/TASK-1", "/api/resource/Access Audit Report/kvkk"):
			with self.subTest(path=path), self.assertRaises(PermissionError):
				self.next_request(path=path)

	def test_a_site_setting_alone_does_not_open_the_access_report(self):
		self.framework.conf["support_session_records"]["consent-1"] = {
			"doctype": "Access Audit Report",
			"name": "kvkk",
		}
		self.approve_report(False)
		self.start()
		self.allow_check()
		self.framework.form_dict = {"record_type": "Activity Log"}
		with self.assertRaises(PermissionError):
			self.next_request(path=self.REPORT_PATH)

	def test_the_follow_scope_does_not_reach_the_access_report(self):
		self.approve_report(True)
		self.allow_redeem(scope="follow")
		self.module.start(TICKET)
		self.allow_check(scope="follow")
		self.framework.form_dict = {"record_type": "Activity Log"}
		with self.assertRaises(PermissionError):
			self.next_request(path=self.REPORT_PATH)

	def test_exact_deadline_closes_open_session_with_expiry_reason(self):
		self.allow_redeem(expires_in=600)
		self.module.start(TICKET)
		self.clock[0] += 540
		self.allow_check(expires_in=60)
		self.next_request()
		self.clock[0] += 60
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once_with("sid-1", reason="Support consent expired")
		self.assertNotIn("plt_support_session:sid:sid-1", self.framework.cache.values)

	def test_expiry_reason_survives_credential_cache_eviction(self):
		self.allow_redeem(expires_in=600)
		self.module.start(TICKET)
		self.clock[0] += 600
		self.framework.cache.delete_value("plt_support_session:sid:sid-1")
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once_with("sid-1", reason="Support consent expired")
		self.framework.logger.return_value.info.assert_called_once_with(
			"%s for %s", "Support consent expired", SUPPORT_USER
		)

	def test_deadline_passed_while_waiting_for_press_denies_read(self):
		self.allow_redeem(expires_in=600)
		self.module.start(TICKET)
		self.clock[0] += 599
		self.allow_check(expires_in=1)

		def delayed_reply(request, timeout):
			self.clock[0] += 1
			return self.press_reply(request, timeout)

		self.press.side_effect = delayed_reply
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once_with("sid-1", reason="Support consent expired")

	def test_the_open_session_key_is_found_by_record_until_the_session_ends(self):
		# CW-P42: a customer write names the session, and only the server can find its key.
		self.start()
		(record_name,) = self.session_records
		self.assertEqual(self.module.open_session_key(record_name), SESSION_KEY)
		self.assertIsNone(self.module.open_session_key("plt-sup-unknown"))
		self.deny("check_tenant_session", {"X-Support-Consent": "revoked"})
		with self.assertRaises(PermissionError):
			self.next_request()
		self.assertIsNone(self.module.open_session_key(record_name))
		self.assertNotIn(f"plt_support_open:record:{record_name}", self.framework.cache.values)

	# 1: a valid consent opens a limited session for this site.
	def test_valid_ticket_opens_a_session_for_the_support_user(self):
		started = self.start()
		self.assertEqual(started, {"user": SUPPORT_USER, "expires_in": 3600})
		self.framework.local.login_manager.login_as.assert_called_once_with(SUPPORT_USER)
		self.assertEqual(
			self.requests, [("press_tr.api.support.redeem_tenant_session", {"ticket": TICKET, "site": SITE})]
		)
		stored = self.framework.cache.values["plt_support_session:sid:sid-1"]
		self.assertEqual(stored["consent"], "consent-1")
		self.assertEqual(self.framework.cache.lifetimes["plt_support_session:sid:sid-1"], 3600)

	# 2: no consent, no session.
	def test_press_refusal_opens_no_session(self):
		self.deny("redeem_tenant_session")
		with self.assertRaises(PermissionError):
			self.module.start(TICKET)
		self.framework.local.login_manager.login_as.assert_not_called()

	def test_unreachable_press_opens_no_session(self):
		self.replies["press_tr.api.support.redeem_tenant_session"] = URLError("down")
		with self.assertRaises(PermissionError):
			self.module.start(TICKET)
		self.framework.local.login_manager.login_as.assert_not_called()

	def test_signed_in_user_cannot_switch_into_a_support_session(self):
		self.framework.session.user = "customer@example.test"
		with self.assertRaises(PermissionError):
			self.start()
		self.press.assert_not_called()

	def test_missing_configuration_opens_no_session(self):
		for key in ["support_press_url", "support_session_user"]:
			with self.subTest(key=key):
				conf = dict(self.framework.conf)
				conf.pop(key)
				with patch.object(self.framework, "conf", conf), self.assertRaises(PermissionError):
					self.start()
		self.framework.local.login_manager.login_as.assert_not_called()

	def test_press_url_must_be_plain_https(self):
		for url in ["http://press.internal.test", "https://user@press.internal.test", "https://p.test/?a=1"]:
			with self.subTest(url=url):
				with (
					patch.dict(self.framework.conf, {"support_press_url": url}),
					self.assertRaises(PermissionError),
				):
					self.start()
		self.press.assert_not_called()

	# 3: the session cannot leave its site.
	def test_grant_for_another_site_is_refused(self):
		self.allow_redeem(site="other.example.test")
		with self.assertRaises(PermissionError):
			self.module.start(TICKET)
		self.framework.local.login_manager.login_as.assert_not_called()

	def test_malformed_press_reply_is_refused(self):
		for changes in [
			{"expires_in": 0},
			{"expires_in": "3600"},
			{"session_key": ""},
			{"consent": None},
			{"consent_version": 0},
			{"consent_version": "1"},
			{"operator_issuer": ""},
			{"operator_subject": None},
			{"keycloak_session_id": "   "},
		]:
			with self.subTest(changes=changes):
				self.allow_redeem(**changes)
				with self.assertRaises(PermissionError):
					self.module.start(TICKET)
		self.framework.local.login_manager.login_as.assert_not_called()

	def test_each_request_is_rechecked_with_press(self):
		self.start()
		self.allow_check()
		self.next_request()
		self.assertEqual(
			self.requests[-1],
			("press_tr.api.support.check_tenant_session", {"session_key": SESSION_KEY, "site": SITE}),
		)
		self.sessions.delete_session.assert_not_called()

	# 4: expiry ends the open session at the next request.
	def test_expired_consent_ends_the_open_session(self):
		self.start()
		self.deny("check_tenant_session")
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once()
		self.assertNotIn("plt_support_session:sid:sid-1", self.framework.cache.values)

	def test_local_expiry_ends_the_session_without_asking_press(self):
		self.start()
		self.clock[0] += 3600
		calls = self.press.call_count
		with self.assertRaises(PermissionError):
			self.next_request()
		self.assertEqual(self.press.call_count, calls)
		self.sessions.delete_session.assert_called_once_with("sid-1", reason="Support consent expired")

	# 5: revocation ends the open session at the next request.
	def test_revoked_consent_ends_the_open_session(self):
		self.start()
		self.allow_check()
		self.next_request()
		self.deny("check_tenant_session", {"X-Support-Consent": "revoked"})
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once_with("sid-1", reason="Support consent revoked")
		self.assertFalse(self.framework.cache.values)

	def test_expired_grant_cannot_start_a_session(self):
		self.allow_redeem(expires_in=0)
		with self.assertRaises(PermissionError):
			self.module.start(TICKET)
		self.framework.local.login_manager.login_as.assert_not_called()
		self.assertFalse(self.framework.cache.values)

	def test_unreachable_press_ends_the_open_session(self):
		self.start()
		self.replies["press_tr.api.support.check_tenant_session"] = URLError("down")
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once()

	def test_check_for_another_consent_ends_the_session(self):
		self.start()
		self.allow_check(consent="consent-2")
		with self.assertRaises(PermissionError):
			self.next_request()

	def test_support_user_without_a_bound_session_is_refused(self):
		self.framework.session.user = SUPPORT_USER
		self.framework.session.sid = "sid-from-elsewhere"
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once()
		self.press.assert_not_called()

	def test_other_users_are_not_affected(self):
		self.framework.session.user = "customer@example.test"
		self.framework.session.sid = "sid-2"
		self.assertIsNone(self.next_request())
		self.sessions.delete_session.assert_not_called()
		self.press.assert_not_called()

	# 6: the support session is never an administrator session.
	def test_support_user_with_administrator_roles_is_refused(self):
		for roles in [
			["System Manager"],
			["Administrator"],
			["Tenant Admin"],
			["PLT Support Session", "System Manager"],
			["PLT Support Session", "Tenant Admin"],
		]:
			with self.subTest(roles=roles):
				self.framework.get_roles.return_value = roles
				with self.assertRaises(PermissionError):
					self.start()
		self.framework.local.login_manager.login_as.assert_not_called()

	def test_closed_scopes_and_scope_drift_are_refused(self):
		for closed_scope in ["control", "impersonate", ""]:
			with self.subTest(scope=closed_scope):
				self.allow_redeem(scope=closed_scope)
				with self.assertRaises(PermissionError):
					self.module.start(TICKET)
		self.allow_redeem(scope="follow")
		self.module.start(TICKET)
		self.allow_check(scope="follow")
		self.assertIsNone(self.next_request("/api/v2/document/ToDo/TASK-1/activity", method="GET"))
		with self.assertRaises(PermissionError):
			self.next_request("/api/resource/ToDo/TASK-1", method="GET")
		self.allow_check(scope="view")
		with self.assertRaises(PermissionError):
			self.next_request("/api/v2/document/ToDo/TASK-1/activity", method="GET")
		self.sessions.delete_session.assert_called_once()

	def test_support_scope_keeps_the_consented_impersonation_switch(self):
		# CC-P230 builds on CC-P231: a follow session with user_impersonate may call only the switch.
		self.allow_redeem(scope="follow", scopes=["user_impersonate"])
		self.module.start(TICKET)
		stored = next(iter(self.session_records.values()))
		self.assertEqual(stored["scope"].splitlines(), ["follow", "ToDo/TASK-1", "user_impersonate"])
		self.allow_check(scope="follow")
		self.assertIsNone(
			self.next_request("/api/method/platform_core.api.auth.impersonate", method="POST")
		)
		self.assertIsNone(self.next_request("/api/v2/document/ToDo/TASK-1/activity"))
		for path, method in [
			("/api/method/platform_core.api.auth.impersonate", "GET"),
			("/api/resource/ToDo/TASK-1", "PUT"),
			("/api/resource/ToDo/TASK-1", "GET"),
		]:
			with self.subTest(path=path, method=method), self.assertRaises(PermissionError):
				self.next_request(path, method=method)
		self.sessions.delete_session.assert_not_called()

	def test_administrator_or_disabled_user_cannot_be_the_support_user(self):
		with (
			patch.dict(self.framework.conf, {"support_session_user": "Administrator"}),
			self.assertRaises(PermissionError),
		):
			self.start()
		self.user_enabled = 0
		with self.assertRaises(PermissionError):
			self.start()
		self.framework.local.login_manager.login_as.assert_not_called()

	def test_header_authenticated_support_requests_are_refused(self):
		self.start()
		self.allow_check()
		calls = self.press.call_count
		self.framework.get_request_header = Mock(return_value="token agent-token")
		with self.assertRaises(PermissionError):
			self.next_request()
		self.assertEqual(self.press.call_count, calls)

	def test_realtime_connections_are_refused_for_the_support_user(self):
		self.start()
		self.allow_check()
		for path in [
			"/api/method/frappe.realtime.get_user_info",
			"/api/v2/method/frappe.realtime.get_user_info",
		]:
			with self.subTest(path=path):
				self.framework.local.request = SimpleNamespace(path=path, method="GET")
				with self.assertRaises(PermissionError):
					self.module.check_request()

	def test_administrator_role_granted_later_ends_the_session(self):
		self.start()
		self.allow_check()
		self.framework.get_roles.return_value = ["PLT Support Session", "System Manager"]
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once()

	def test_truncated_press_reply_ends_the_session(self):
		import http.client

		self.start()
		self.replies["press_tr.api.support.check_tenant_session"] = http.client.IncompleteRead(b"")
		with self.assertRaises(PermissionError):
			self.next_request()
		self.sessions.delete_session.assert_called_once()

	def test_session_key_is_never_returned_to_the_browser(self):
		started = self.start()
		self.assertNotIn(SESSION_KEY, json.dumps(started))


class SupportSessionTranslationTest(unittest.TestCase):
	# The tenant user sees the refusal text, so every message needs its Turkish row with the same context.
	def test_every_message_has_a_turkish_row_with_its_context(self):
		source = MODULE.read_text(encoding="utf-8")
		messages = set(re.findall(r'_\(\s*"([^"]+)",\s*context="([^"]+)"', source))
		self.assertTrue(messages)
		with TURKISH_CATALOG.open(encoding="utf-8", newline="") as catalog:
			rows = {(row[0], row[2]) for row in csv.reader(catalog) if len(row) == 3 and row[1]}
		self.assertEqual(messages - rows, set())


if __name__ == "__main__":
	unittest.main()
