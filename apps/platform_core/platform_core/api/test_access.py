"""Authorization tests of the access endpoints. The security gate requires these two tests for each endpoint.

The detailed behavior tests are in the `platform_core/erisim/tests/` folder.
"""

import frappe

from platform_core.access.tests.base import DOCTYPE, EMPLOYEE_1, EMPLOYEE_2, ROLE_EMPLOYEE, AccessRuleTestCase

FIELD_BODY = {"doctype": DOCTYPE, "fieldname": "salary_amount", "permlevel": 0}
ROW_BODY = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE, "permissions": {"read": True}}
LEVEL_BODY = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE, "permlevel": 1, "read": True, "write": True}


class TestAccessEndpoints(AccessRuleTestCase):
	def explain(self, client, name: str, **query):
		return self.api(
			client, "GET", "explain_permission", query={"doctype": DOCTYPE, "name": name, **query}
		)

	def test_explain_permission_guest_denied(self):
		response = self.explain(self.anonymous(), self.records[EMPLOYEE_1])

		self.assertEqual(response.status_code, 403)

	def test_explain_permission_foreign_data_denied(self):
		"""An employee cannot ask about the permission of someone else. On the record of someone else a single denial reason is returned."""
		client = self.login(EMPLOYEE_1)

		other_user = self.explain(client, self.records[EMPLOYEE_1], user=EMPLOYEE_2)
		other_record = self.explain(client, self.records[EMPLOYEE_2])
		rule_doctype = self.api(
			client, "GET", "explain_permission", query={"doctype": "PLT Access Rule", "name": "AR-00001"}
		)

		self.assertEqual(other_user.status_code, 403)
		self.assertEqual(other_record.status_code, 200)
		self.assertFalse(other_record.json["message"]["allowed"])
		self.assertEqual(other_record.json["message"]["reason"], "not_permitted_or_missing")
		self.assertEqual(other_record.json["message"]["rules"], [])
		self.assertEqual(rule_doctype.status_code, 403)

	def test_get_access_summary_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "get_access_summary", query={"doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)

	def test_get_access_summary_foreign_data_denied(self):
		"""The employee has no read permission on the “Access Rule” document type."""
		response = self.api(
			self.login(EMPLOYEE_1), "GET", "get_access_summary", query={"doctype": "PLT Access Rule"}
		)

		self.assertEqual(response.status_code, 403)

	def test_set_field_level_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "set_field_level", body=FIELD_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.get_meta(DOCTYPE).get_field("salary_amount").permlevel, 1)

	def test_set_field_level_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "set_field_level", body=FIELD_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.get_meta(DOCTYPE).get_field("salary_amount").permlevel, 1)

	def test_set_level_access_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "set_level_access", body=LEVEL_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_set_level_access_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "set_level_access", body=LEVEL_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	# --- G-62: role permission rows. The holder's own tests are in `access/tests/test_tenant_admin.py`. ---

	def test_list_role_permissions_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_role_permissions", query={"doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)

	def test_list_role_permissions_foreign_data_denied(self):
		"""An employee has neither the “System Manager” nor the “Tenant Admin” role."""
		response = self.api(
			self.login(EMPLOYEE_1), "GET", "list_role_permissions", query={"doctype": DOCTYPE}
		)

		self.assertEqual(response.status_code, 403)

	def test_set_role_permission_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "set_role_permission", body=ROW_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_set_role_permission_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "set_role_permission", body=ROW_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_remove_role_permission_guest_denied(self):
		body = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE}
		response = self.api(self.anonymous(), "POST", "remove_role_permission", body=body)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_remove_role_permission_foreign_data_denied(self):
		body = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE}
		response = self.api(self.login(EMPLOYEE_1), "POST", "remove_role_permission", body=body)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	# --- G-98: the Permission Log page. The holder's own tests are in `access/tests/test_permission_log.py`. ---

	def test_list_permission_logs_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_permission_logs", query={"for_doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_permission_logs_foreign_data_denied(self):
		"""An employee reads no log row, not even the rows of its own record."""
		client = self.login(EMPLOYEE_1)

		for query in (
			{},
			{"for_doctype": DOCTYPE},
			{"for_doctype": DOCTYPE, "for_document": self.records[EMPLOYEE_1]},
			{"for_doctype": DOCTYPE, "for_document": self.records[EMPLOYEE_2]},
		):
			with self.subTest(query=query):
				response = self.api(client, "GET", "list_permission_logs", query=query)

				self.assertEqual(response.status_code, 403)
				self.assertNotIn("message", response.json)

	# --- G-64: the AI Action Log page. The holder's own tests are in `access/tests/test_ai_action_log.py`. ---

	def test_list_ai_action_logs_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_ai_action_logs", query={"target_doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_ai_action_logs_foreign_data_denied(self):
		"""An employee reads no AI log row, not even the rows about its own record."""
		client = self.login(EMPLOYEE_1)

		for query in (
			{},
			{"target_doctype": DOCTYPE},
			{"target_doctype": DOCTYPE, "target_name": self.records[EMPLOYEE_1]},
			{"target_doctype": DOCTYPE, "target_name": self.records[EMPLOYEE_2]},
		):
			with self.subTest(query=query):
				response = self.api(client, "GET", "list_ai_action_logs", query=query)

				self.assertEqual(response.status_code, 403)
				self.assertNotIn("message", response.json)
