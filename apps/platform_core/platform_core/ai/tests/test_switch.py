# SPDX-License-Identifier: MIT
import frappe

from platform_core.ai.tests.base import DESK_USER, DOCTYPE, MANAGER, AiTestCase
from platform_core.model_gateway.api import require_enabled

SETTINGS = "PLT AI Settings"
RESOURCE = "/api/resource/PLT AI Settings/PLT AI Settings"


class TestSiteSwitch(AiTestCase):
	def setUp(self):
		super().setUp()
		previous = frappe.db.get_singles_dict(SETTINGS).get("disable_ai")
		self.addCleanup(self.restore_setting, previous)

	def restore_setting(self, previous):
		if previous is None:
			frappe.db.delete("Singles", {"doctype": SETTINGS, "field": "disable_ai"})
		else:
			frappe.db.set_single_value(SETTINGS, "disable_ai", previous)
		frappe.db.commit()  # nosemgrep: frappe-request-commit -- restore the setting after HTTP requests

	def test_absent_setting_and_subsequent_changes(self):
		frappe.db.delete("Singles", {"doctype": SETTINGS, "field": "disable_ai"})
		require_enabled()
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		with self.assertRaises(frappe.PermissionError):
			require_enabled()
		frappe.db.set_single_value(SETTINGS, "disable_ai", 0)
		require_enabled()

	def test_only_manager_can_read_and_change_settings(self):
		for user, status in ((MANAGER, 200), (DESK_USER, 403)):
			client = self.login(user)
			with self.subTest(user=user):
				self.assertEqual(self.send(client, "GET", RESOURCE).status_code, status)
				response = self.send(client, "PUT", RESOURCE, body={"disable_ai": int(user == MANAGER)})
				self.assertEqual(response.status_code, status)
		with self.assertRaises(frappe.PermissionError):
			require_enabled()

	def test_disabled_site_refuses_tools_and_tokens_but_allows_read_and_cleanup(self):
		manager = self.login(MANAGER)
		record = self.make_record(MANAGER)
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		call = self.rpc(manager, "tools/call", {"name": "plt_get_document", "arguments": {}})
		self.assertEqual(call.status_code, 403)
		self.assertEqual(self.human(manager, "POST", "issue_agent_token", body={}).status_code, 403)
		read = self.send(manager, "GET", f"/api/resource/{DOCTYPE}/{record}")
		self.assertEqual(read.status_code, 200)
		self.assertEqual(read.json["data"]["name"], record)
		self.assertEqual(self.human(manager, "GET", "list_proposals").status_code, 200)
		self.assertEqual(self.confirmed_purge(manager).status_code, 200)
		self.assertEqual(self.send(manager, "PUT", RESOURCE, body={"disable_ai": 0}).status_code, 200)
		self.assertTrue(self.issue_token(manager))
