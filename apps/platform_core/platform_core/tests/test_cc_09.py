# SPDX-License-Identifier: MIT
"""CC-09: the read permission and the change permission of a record are separate.

Record O1 has one reader and one editor. Both users hold the same role permission on the
document type, so the role permission alone would let both of them change the record.
The access rules of `platform_core.access` decide on the record: the reader's rule gives
only read, the editor's rule gives read and write.

The requests go through the WSGI application of Frappe (D-6), so the session, the HTTP
method and the permission hooks of `hooks.py` run on the real path. All people and records
are made up. The class sets up and deletes its own roles, users, rules and record.
"""

import frappe
from frappe.utils.password import update_password

from platform_core.access.tests.base import (
	DOCTYPE,
	EMPLOYEE_1,
	PASSWORD,
	ROLE_NO_RULE,
	AccessRuleTestCase,
)

ROLE_READER = "CC09 Reader"
ROLE_EDITOR = "CC09 Editor"
READER = "cc09.reader@example.test"
EDITOR = "cc09.editor@example.test"
RECORD_TITLE = "Record O1"
CHANGED_TITLE = "Record O1 changed"
# Both rules select the record by the same titles. Only the write flag differs between them.
O1_FILTER = f'[["title", "in", ["{RECORD_TITLE}", "{CHANGED_TITLE}"]]]'

# `ROLE_NO_RULE` gives both users the full level 0 role permission of the test type.
# The rule role is the only difference between the two users.
USERS = ((READER, ROLE_READER), (EDITOR, ROLE_EDITOR))


def ensure_cc09_roles() -> None:
	"""The access rules link to these roles, so the roles exist before the rules."""
	for _user, role in USERS:
		if not frappe.db.exists("Role", role):
			frappe.get_doc(doctype="Role", role_name=role, desk_access=1).insert()


def ensure_cc09_people() -> None:
	for user, role in USERS:
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				doctype="User",
				email=user,
				first_name=user.split("@")[0],
				send_welcome_email=0,
				roles=[{"role": ROLE_NO_RULE}, {"role": role}],
			).insert()
			update_password(user, PASSWORD)
	frappe.db.delete("User Permission", {"user": ("in", [user for user, _role in USERS])})
	frappe.clear_cache()


class TestCC09ReadAndWriteAreSeparate(AccessRuleTestCase):
	RULES = (
		{
			"title": "CC09 reader reads O1",
			"role": ROLE_READER,
			"scope": "all",
			"filters": O1_FILTER,
			"allow_read": 1,
			"priority": 10,
		},
		{
			"title": "CC09 editor changes O1",
			"role": ROLE_EDITOR,
			"scope": "all",
			"filters": O1_FILTER,
			"allow_read": 1,
			"allow_write": 1,
			"priority": 20,
		},
	)

	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		ensure_cc09_roles()
		# The base class sets up the shared roles and the rules. The users below need `ROLE_NO_RULE`.
		super().setUpClass()
		ensure_cc09_people()
		cls.record = cls.insert_record(EMPLOYEE_1, title=RECORD_TITLE)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def reset_record(self):
		frappe.db.set_value(DOCTYPE, self.record, {"title": RECORD_TITLE, "status": "Open"})
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def setUp(self):
		super().setUp()
		self.reset_record()
		self.addCleanup(self.reset_record)

	def test_cc_09_read_and_write_are_checked_separately_on_the_record(self):
		doc = frappe.get_doc(DOCTYPE, self.record)

		self.assertTrue(frappe.has_permission(DOCTYPE, "read", doc, user=READER))
		self.assertFalse(frappe.has_permission(DOCTYPE, "write", doc, user=READER))
		self.assertTrue(frappe.has_permission(DOCTYPE, "read", doc, user=EDITOR))
		self.assertTrue(frappe.has_permission(DOCTYPE, "write", doc, user=EDITOR))

	def test_cc_09_a_only_the_editors_change_is_saved(self):
		reader = self.login(READER)
		editor = self.login(EDITOR)
		change = {"status": "Closed"}

		self.assertEqual(self.rest_get(reader, self.record).status_code, 200)
		reader_response = self.rest_put(reader, self.record, change)
		self.assertEqual(reader_response.status_code, 403)
		self.assertEqual(self.stored(self.record, "status"), "Open")

		editor_response = self.rest_put(editor, self.record, change)
		self.assertEqual(editor_response.status_code, 200)
		self.assertEqual(self.stored(self.record, "status"), "Closed")

	def test_cc_09_b_readers_direct_write_is_denied_and_value_stays(self):
		reader = self.login(READER)

		rest = self.rest_put(reader, self.record, {"title": CHANGED_TITLE})
		set_value = self.send(
			reader,
			"POST",
			"/api/method/frappe.client.set_value",
			body={"doctype": DOCTYPE, "name": self.record, "fieldname": "title", "value": CHANGED_TITLE},
		)

		self.assertEqual(rest.status_code, 403)
		self.assertEqual(set_value.status_code, 403)
		self.assertEqual(self.stored(self.record, "title"), RECORD_TITLE)
