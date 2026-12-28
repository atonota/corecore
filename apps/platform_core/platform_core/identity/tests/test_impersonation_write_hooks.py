# SPDX-License-Identifier: MIT
"""Rename and delete through the real document events, with and without a support session.

Expected rules:
- Frappe calls `before_rename` and `after_rename` handlers with the old name, the new name and the
  merge flag after the method name (`frappe/model/rename_doc.py`). A normal session can rename and
  delete a record.
- A support session (CC-P231) can rename and delete a customer record. Each step gets an audit row.
- A support session never renames, merges or deletes a restricted record type, such as `Role`.
- A support session never merges two records of any type. The merge rewrites links in SQL, also in
  `User Permission`, and no document event sees that change (`rename_dynamic_links`).
- A support session without its server-side binding cannot rename or delete any record.

The tests call the endpoints that the panel calls: `frappe.client.rename_doc` and `frappe.client.delete`.
The user is Administrator, so no other permission rule can cause the refusal.
"""

import json
import time

import frappe
from frappe.client import delete, rename_doc
from frappe.tests import IntegrationTestCase

from platform_core.identity import impersonation

CUSTOMER_TYPE = "Contact"
RESTRICTED_TYPE = "Role"
PREFIX = "Fictional Support Rename"
SUPPORT_SID = "test-support-session-sid"
SUPPORT_RECORD = "test-support-session"
SUPPORT_USER = "support-session@example.test"
OPERATOR_SUBJECT = "00000000-0000-4000-8000-00000000a001"
REFUSED = "cannot be modified during impersonation"


class TestImpersonationWriteHooks(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		self.contact = self.insert(CUSTOMER_TYPE, first_name=f"{PREFIX} Contact")
		self.role = self.insert(RESTRICTED_TYPE, role_name=f"{PREFIX} Role", desk_access=0)
		self.other_role = self.insert(RESTRICTED_TYPE, role_name=f"{PREFIX} Other", desk_access=0)

	def insert(self, doctype, **fields):
		return frappe.get_doc({"doctype": doctype, **fields}).insert().name

	def open_support_session(self, *, bound=True):
		"""Makes the current session a support session, as the consented switch leaves it."""
		session = frappe.session
		old_sid, old_impersonator = session.sid, session.data.get("impersonated_by")
		key = f"{impersonation.BINDING_SID_PREFIX}{SUPPORT_SID}"

		def close():
			session.sid = old_sid
			session.data["impersonated_by"] = old_impersonator
			frappe.cache.delete_value(key)

		self.addCleanup(close)
		session.sid = SUPPORT_SID
		session.data["impersonated_by"] = SUPPORT_USER
		if bound:
			now = time.time()
			binding = impersonation.ActiveImpersonationBinding(
				sid=SUPPORT_SID,
				site=frappe.local.site,
				support_session=SUPPORT_RECORD,
				press_consent="test-consent",
				consent_version=1,
				session_key="test-session-key-fake",
				user_consent_id="test-user-consent",
				impersonated_by=SUPPORT_USER,
				target_user=session.user,
				operator_issuer="https://identity.example.test/realms/platform",
				operator_subject=OPERATOR_SUBJECT,
				keycloak_session_id="test-keycloak-session",
				reason="Fictional support request",
				started_at=now,
				ends_at=now + 600,
			)
			frappe.cache.set_value(key, binding.to_dict(), expires_in_sec=600)

	def audited_actions(self, name):
		# Frappe clears the reference fields of `Activity Log` when it deletes the record. The content keeps them.
		rows = frappe.get_all("Activity Log", filters={"operation": "Impersonate Write"}, pluck="content")
		return {
			detail["action"]
			for detail in map(json.loads, rows)
			if detail["reference_doctype"] == CUSTOMER_TYPE
			and detail["reference_name"] == name
			and detail["support_session"] == SUPPORT_RECORD
			and detail["operator_subject"] == OPERATOR_SUBJECT
		}

	def test_normal_session_renames_a_record(self):
		for doctype, name in ((CUSTOMER_TYPE, self.contact), (RESTRICTED_TYPE, self.role)):
			with self.subTest(doctype=doctype):
				renamed = rename_doc(doctype, name, f"{name} Renamed")
				self.assertEqual(renamed, f"{name} Renamed")
				self.assertFalse(frappe.db.exists(doctype, name))
				self.assertTrue(frappe.db.exists(doctype, renamed))

	def test_normal_session_merges_a_record(self):
		rename_doc(RESTRICTED_TYPE, self.role, self.other_role, merge=True)
		self.assertFalse(frappe.db.exists(RESTRICTED_TYPE, self.role))
		self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.other_role))

	def test_normal_session_deletes_a_record(self):
		for doctype, name in ((CUSTOMER_TYPE, self.contact), (RESTRICTED_TYPE, self.role)):
			with self.subTest(doctype=doctype):
				delete(doctype, name)
				self.assertFalse(frappe.db.exists(doctype, name))

	def test_support_session_renames_a_customer_record_with_an_audit_row(self):
		self.open_support_session()
		renamed = rename_doc(CUSTOMER_TYPE, self.contact, f"{self.contact} Renamed")
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, renamed))
		self.assertIn("rename", self.audited_actions(renamed))

	def test_support_session_deletes_a_customer_record_with_an_audit_row(self):
		self.open_support_session()
		delete(CUSTOMER_TYPE, self.contact)
		self.assertFalse(frappe.db.exists(CUSTOMER_TYPE, self.contact))
		self.assertIn("delete", self.audited_actions(self.contact))

	def test_support_session_never_renames_or_merges_a_restricted_record(self):
		self.open_support_session()
		for new_name, merge in ((f"{self.role} Renamed", False), (self.other_role, True)):
			with self.subTest(merge=merge):
				with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
					rename_doc(RESTRICTED_TYPE, self.role, new_name, merge=merge)
				self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.role))
				self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.other_role))

	def test_support_session_never_merges_customer_records(self):
		target = self.insert(CUSTOMER_TYPE, first_name=f"{PREFIX} Target")
		permission = self.insert(
			"User Permission", user="Administrator", allow=CUSTOMER_TYPE, for_value=self.contact
		)
		self.open_support_session()
		for merge in (True, 1, "1", "true"):
			with (
				self.subTest(merge=merge),
				self.assertRaisesRegex(frappe.PermissionError, "not permitted during impersonation"),
			):
				rename_doc(CUSTOMER_TYPE, self.contact, target, merge=merge)
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, self.contact))
		self.assertEqual(frappe.db.get_value("User Permission", permission, "for_value"), self.contact)

	def test_support_session_never_deletes_a_restricted_record(self):
		self.open_support_session()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			delete(RESTRICTED_TYPE, self.role)
		self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.role))

	def test_support_session_without_its_binding_cannot_rename(self):
		# The refusal comes after the rename. The failed request rolls its transaction back.
		self.open_support_session(bound=False)
		with self.assertRaisesRegex(frappe.PermissionError, "impersonation session has ended"):
			rename_doc(CUSTOMER_TYPE, self.contact, f"{self.contact} Renamed")

	def test_support_session_without_its_binding_cannot_delete(self):
		self.open_support_session(bound=False)
		with self.assertRaisesRegex(frappe.PermissionError, "impersonation session has ended"):
			delete(CUSTOMER_TYPE, self.contact)
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, self.contact))
