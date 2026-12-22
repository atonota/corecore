# SPDX-License-Identifier: MIT
"""G-85: agent-token reads respect document and field permissions."""

import json

import frappe

from platform_core.ai.tests.base import DESK_USER, DOCTYPE, USER_A, USER_B, AiTestCase


class TestPermissionParity(AiTestCase):
	def assert_call_log(self, tool, user, decision, **target):
		log = self.last_log(tool=tool, target_doctype=DOCTYPE, **target)
		self.assertIsNotNone(log)
		self.assertEqual(log.decision, decision)
		self.assertEqual(log.user, user)
		self.assertEqual(log.principal, "agent_token")

	def test_list_denies_doctype_without_read_permission(self):
		private_title = "Private doctype title"
		self.make_record(USER_A, title=private_title)
		token = self.issue_token(self.login(DESK_USER))

		response = self.call_tool(
			self.anonymous(), "plt_list_documents", {"doctype": DOCTYPE, "fields": ["title"]}, token=token
		)

		self.assert_denied(response, "permission")
		self.assertNotIn(private_title, json.dumps(response))
		self.assert_call_log("plt_list_documents", DESK_USER, "denied")

	def test_get_denies_another_owners_document(self):
		private_title = "Private document title"
		name = self.make_record(USER_B, title=private_title)
		token = self.issue_token(self.login(USER_A))

		response = self.call_tool(
			self.anonymous(), "plt_get_document", {"doctype": DOCTYPE, "name": name}, token=token
		)

		self.assert_denied(response, "permission")
		self.assertNotIn(private_title, json.dumps(response))
		self.assert_call_log("plt_get_document", USER_A, "denied", target_name=name)

	def test_list_denies_level_one_field(self):
		private_note = "Private listing note"
		name = self.make_record(USER_A)
		frappe.db.set_value(DOCTYPE, name, "internal_note", private_note)
		frappe.db.commit()  # nosemgrep: frappe-request-commit -- test setup, the request reads on another connection
		token = self.issue_token(self.login(USER_A))

		response = self.call_tool(
			self.anonymous(),
			"plt_list_documents",
			{"doctype": DOCTYPE, "fields": ["internal_note"], "filters": {"name": name}},
			token=token,
		)

		self.assert_denied(response, "field_not_permitted")
		self.assertNotIn(private_note, json.dumps(response))
		self.assert_call_log("plt_list_documents", USER_A, "denied")

	def test_get_omits_level_one_field_from_own_document(self):
		private_note = "Private document note"
		name = self.make_record(USER_A)
		frappe.db.set_value(DOCTYPE, name, "internal_note", private_note)
		frappe.db.commit()  # nosemgrep: frappe-request-commit -- test setup, the request reads on another connection
		token = self.issue_token(self.login(USER_A))

		response = self.call_tool(
			self.anonymous(), "plt_get_document", {"doctype": DOCTYPE, "name": name}, token=token
		)

		self.assertFalse(response["isError"], response)
		document = response["structuredContent"]["document"]
		self.assertEqual(document["name"], name)
		self.assertNotIn("internal_note", document)
		self.assertNotIn(private_note, json.dumps(response))
		self.assert_call_log("plt_get_document", USER_A, "allowed", target_name=name)
