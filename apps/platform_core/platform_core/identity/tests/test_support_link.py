# SPDX-License-Identifier: MIT
"""CW-P42: a customer write names its support session, and the server verifies the name.

Run: python3 -B -m unittest discover -s apps/platform_core/platform_core/identity/tests
-p test_support_link.py
"""

import importlib
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[3]
SITE = "tenant.example.test"
OTHER_SITE = "other.example.test"
CUSTOMER = "owner@example.test"
SUPPORT_USER = "support-session@platform.invalid"
CONSENT = "sup-0001"
RECORD = "plt-sup-1"
SESSION_KEY = "k" * 43
NOW = datetime(2026, 12, 27, 12, 0)


class SupportLinkCase(unittest.TestCase):
	def setUp(self):
		self.headers = {"X-Support-Session": CONSENT}
		self.cache = {}
		self.records = [
			{
				"name": RECORD,
				"consent": CONSENT,
				"operator_issuer": "https://id.example.test/realms/platform",
				"operator_subject": "operator-subject",
				"ended_at": None,
				"expires_at": NOW + timedelta(hours=1),
			}
		]
		framework = ModuleType("frappe")
		framework.__path__ = []
		framework._ = lambda text, context=None: text
		framework.PermissionError = PermissionError
		framework.conf = {"support_session_user": SUPPORT_USER}
		framework.cache = SimpleNamespace(
			get_value=self.cache.get,
			set_value=lambda key, stored, expires_in_sec=None: self.cache.__setitem__(key, stored),
			delete_value=lambda key: self.cache.pop(key, None),
		)
		framework.session = SimpleNamespace(user=CUSTOMER, sid="customer-sid", data={})
		framework.local = SimpleNamespace(
			site=SITE,
			session=framework.session,
			request=SimpleNamespace(method="POST", path="/api/method/platform_core.api.ai.approve_proposal"),
		)
		framework.get_request_header = lambda name, default=None: self.headers.get(name, default)
		framework.utils = ModuleType("frappe.utils")
		framework.utils.now_datetime = lambda: NOW
		framework.get_all = Mock(side_effect=self.find_sessions)
		# Frappe 16.68 stores the hash of the session id, not the id that the browser holds.
		framework.sessions = SimpleNamespace(hash_sid="hash:{}".format)
		self.session_rows = {"hash:support-sid"}
		framework.db = SimpleNamespace(
			get_value=lambda doctype, filters, fieldname, order_by=None: (
				"operator@example.test"
				if (doctype, fieldname) == ("Sessions", "user") and filters["sid"] in self.session_rows
				else None
			)
		)

		def throw(message, exception):
			raise exception(message)

		framework.throw = throw
		self.framework = framework
		for patcher in (
			patch.object(sys, "path", [str(APP), *sys.path]),
			patch.dict(sys.modules),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		for loaded in [key for key in sys.modules if key.split(".")[0] == "platform_core"]:
			del sys.modules[loaded]
		sys.modules.update(
			{"frappe": framework, "frappe.utils": framework.utils, "frappe.sessions": framework.sessions}
		)
		self.link = importlib.import_module("platform_core.identity.support_link")
		self.support_session = self.link.support_session
		self.press = Mock(return_value={"consent": CONSENT, "expires_in": 1800})
		self.support_session._call_press = self.press
		self.history = Mock()
		self.link.audit_history.append_audit_event = self.history
		self.open_session()

	def open_session(self, sid="support-sid"):
		self.cache[self.support_session.OPEN_PREFIX + RECORD] = sid
		self.cache[self.support_session.CACHE_PREFIX + sid] = {
			"consent": CONSENT,
			"session_key": SESSION_KEY,
			"record_name": RECORD,
		}

	def find_sessions(self, _doctype, filters, fields, order_by, limit):
		self.assertEqual(filters["ended_at"], ["is", "not set"])
		self.assertEqual(filters["expires_at"], [">", NOW])
		return [
			{field: record[field] for field in fields}
			for record in self.records
			if record["consent"].casefold() == filters["consent"].casefold()
			and record["ended_at"] is None
			and record["expires_at"] > NOW
		][:limit]

	def write(self, doctype="ToDo", name="TASK-1"):
		document = SimpleNamespace(doctype=doctype, name=name, flags=SimpleNamespace(in_insert=False))
		self.link.audit_write(document)

	def assert_refused(self):
		with self.assertRaises(PermissionError):
			self.link.check_request()
		self.write()
		self.history.assert_not_called()

	def test_a_verified_session_is_linked_to_every_written_document(self):
		self.link.check_request()
		self.press.assert_called_once_with(
			self.support_session.CHECK_METHOD, {"session_key": SESSION_KEY, "site": SITE}
		)
		self.write()
		self.link.audit_rename(
			SimpleNamespace(doctype="ToDo", name="TASK-2"), "after_rename", "a", "b", False
		)
		self.link.audit_delete(SimpleNamespace(doctype="ToDo", name="TASK-3"))
		events = [call.args[0] for call in self.history.call_args_list]
		self.assertEqual([event.reference_name for event in events], ["TASK-1", "TASK-2", "TASK-3"])
		content = json.loads(events[0].content)
		self.assertEqual(content["event"], "support_linked_write")
		self.assertEqual(content["support_session"], RECORD)
		self.assertEqual(content["consent"], CONSENT)
		self.assertEqual(content["reference_doctype"], "ToDo")
		self.assertNotIn(SESSION_KEY, events[0].content)
		self.assertEqual([json.loads(event.content)["action"] for event in events][1:], ["rename", "delete"])

	def test_the_audit_history_records_are_not_linked_again(self):
		self.link.check_request()
		self.write(doctype="Activity Log")
		self.history.assert_not_called()

	def test_a_request_without_the_header_is_untouched(self):
		self.headers.clear()
		self.link.check_request()
		self.write()
		self.history.assert_not_called()
		self.press.assert_not_called()

	def test_the_link_of_an_earlier_request_is_cleared(self):
		self.link.check_request()
		self.headers.clear()
		self.link.check_request()
		self.write()
		self.history.assert_not_called()

	def test_a_read_request_ignores_the_header(self):
		for method in ("GET", "HEAD", "OPTIONS"):
			self.framework.local.request.method = method
			self.link.check_request()
		self.write()
		self.history.assert_not_called()
		self.press.assert_not_called()

	def test_an_unknown_or_malformed_name_is_refused(self):
		for claimed in ("sup-9999", RECORD, "SUP-0001", "", " ", "a\nb", "x" * 141):
			with self.subTest(claimed=claimed):
				self.headers["X-Support-Session"] = claimed
				self.assert_refused()
		self.press.assert_not_called()

	def test_an_ended_or_expired_session_is_refused(self):
		self.records[0]["ended_at"] = NOW
		self.assert_refused()
		self.records[0].update(ended_at=None, expires_at=NOW)
		self.assert_refused()
		self.press.assert_not_called()

	def test_a_session_whose_row_is_gone_is_refused(self):
		self.session_rows.clear()
		self.assert_refused()
		self.press.assert_not_called()

	def test_a_session_that_is_closed_in_the_cache_is_refused(self):
		self.cache.pop(self.support_session.CACHE_PREFIX + "support-sid")
		self.assert_refused()
		self.press.assert_not_called()

	def test_a_revoked_consent_or_a_foreign_site_is_refused_by_press(self):
		for problem in (self.support_session._ConsentRevokedError(), PermissionError("site or team")):
			with self.subTest(problem=type(problem).__name__):
				self.press.side_effect = problem
				self.assert_refused()

	def test_another_consent_or_an_expired_answer_is_refused(self):
		for reply in ({"consent": "sup-0002", "expires_in": 60}, {"consent": CONSENT, "expires_in": 0}, {}):
			with self.subTest(reply=reply):
				self.press.return_value = reply
				self.assert_refused()

	def test_only_the_customer_session_may_name_a_support_session(self):
		for user in ("Guest", "", SUPPORT_USER):
			with self.subTest(user=user):
				self.framework.session.user = user
				self.assert_refused()
		self.framework.session.user = CUSTOMER
		self.framework.session.data = {"impersonated_by": SUPPORT_USER}
		self.assert_refused()
		self.press.assert_not_called()

	def test_a_request_with_a_token_is_refused(self):
		for authorization in ("Bearer agent-token", "token key:secret", "ServiceKey sample"):
			with self.subTest(authorization=authorization):
				self.headers["Authorization"] = authorization
				self.assert_refused()
		del self.headers["Authorization"]
		for marker in ("yz_agent", "mcp_oauth", "identity_service_claims", "mobile_identity"):
			with self.subTest(marker=marker):
				setattr(self.framework.local, marker, {"user": CUSTOMER})
				self.assert_refused()
				delattr(self.framework.local, marker)
		self.press.assert_not_called()

	def test_the_check_runs_after_every_credential_hook(self):
		hooks = importlib.import_module("platform_core.hooks")
		order = hooks.auth_hooks
		check = "platform_core.identity.support_link.check_request"
		self.assertEqual(order.count(check), 1)
		self.assertGreater(
			order.index(check), order.index("platform_core.identity.support_session.check_request")
		)
		# A site cache clear keeps the impersonation binding, so it keeps the open key too.
		self.assertIn(self.support_session.OPEN_PREFIX, hooks.persistent_cache_keys)
		everything = hooks.doc_events["*"]
		self.assertIn("platform_core.identity.support_link.audit_write", everything["on_change"])
		self.assertIn("platform_core.identity.support_link.audit_rename", everything["after_rename"])
		self.assertIn("platform_core.identity.support_link.audit_delete", everything["on_trash"])


if __name__ == "__main__":
	unittest.main()
