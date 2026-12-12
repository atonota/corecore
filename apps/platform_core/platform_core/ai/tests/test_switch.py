# SPDX-License-Identifier: MIT
from unittest.mock import patch

import frappe
from frappe.core.doctype.user.user import generate_keys

from platform_core.ai.tests.base import API, DESK_USER, DOCTYPE, MANAGER, AiTestCase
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

	def test_disabled_site_refuses_manager_connection_test_before_adapter(self):
		manager_client = self.login(MANAGER)
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		with (
			patch("platform_core.model_gateway.gateway._target") as resolve_target,
			patch("platform_core.model_gateway.adapters.complete") as adapter_call,
		):
			response = self.send(
				manager_client,
				"POST",
				"/api/method/platform_core.api.model.test_api",
				body={"api": "fixture-api", "model": "fixture-model"},
			)
		self.assertEqual(response.status_code, 403)
		resolve_target.assert_not_called()
		adapter_call.assert_not_called()

	def test_disabled_site_requires_human_session_to_issue_token(self):
		keys = generate_keys(MANAGER)
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		response = self.send(
			self.anonymous(),
			"POST",
			API + "issue_agent_token",
			body={},
			headers={"Authorization": f"token {keys['api_key']}:{keys['api_secret']}"},
		)
		self.assertEqual(response.status_code, 403)
		log = self.last_log(tool="issue_agent_token", deny_reason="not_human_session")
		self.assertIsNotNone(log)
		self.assertEqual(log.user, MANAGER)

	def test_disabled_site_logs_human_token_denial_once(self):
		client = self.login(MANAGER)
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		before = frappe.db.count("PLT AI Action Log")
		response = self.human(client, "POST", "issue_agent_token", body={})
		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.count("PLT AI Action Log"), before + 1)
		log = self.last_log(user=MANAGER, principal="human_session", stage="auth", decision="denied")
		self.assertIsNotNone(log)
		self.assertEqual(log.deny_reason, "ai_disabled")
		self.assertEqual(log.tool, "issue_agent_token")

	def test_disabled_site_logs_requested_tool_denial_once(self):
		client = self.login(MANAGER)
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		before = frappe.db.count("PLT AI Action Log")
		response = self.rpc(client, "tools/call", {"name": "plt_get_document", "arguments": {}})
		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.count("PLT AI Action Log"), before + 1)
		log = self.last_log(user=MANAGER, principal="human_session", stage="call", decision="denied")
		self.assertIsNotNone(log)
		self.assertEqual(log.deny_reason, "ai_disabled")
		self.assertEqual(log.tool, "plt_get_document")

	def test_disabled_site_spends_last_token_call_before_proposal(self):
		manager_client = self.login(MANAGER)
		with patch("platform_core.ai.agent_token.MAX_CALLS", 1):
			token = self.issue_token(manager_client)
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		params = {
			"name": "plt_create_document",
			"arguments": {"doctype": DOCTYPE, "data": {"title": "Test"}},
		}
		client = self.anonymous()
		with patch("platform_core.ai.proposals.open_proposal") as open_proposal:
			self.assertEqual(self.rpc(client, "tools/call", params, token=token).status_code, 403)
			self.assertEqual(self.rpc(client, "tools/call", params, token=token).status_code, 401)
			open_proposal.assert_not_called()

	def test_disabled_site_refuses_tools_and_tokens_but_allows_read_and_cleanup(self):
		manager_client = self.login(MANAGER)
		record = self.make_record(MANAGER)
		frappe.db.set_single_value(SETTINGS, "disable_ai", 1)
		call = self.rpc(manager_client, "tools/call", {"name": "plt_get_document", "arguments": {}})
		self.assertEqual(call.status_code, 403)
		self.assertEqual(self.human(manager_client, "POST", "issue_agent_token", body={}).status_code, 403)
		read = self.send(manager_client, "GET", f"/api/resource/{DOCTYPE}/{record}")
		self.assertEqual(read.status_code, 200)
		self.assertEqual(read.json["data"]["name"], record)
		self.assertEqual(self.human(manager_client, "GET", "list_proposals").status_code, 200)
		self.assertEqual(self.confirmed_purge(manager_client).status_code, 200)
		self.assertEqual(self.send(manager_client, "PUT", RESOURCE, body={"disable_ai": 0}).status_code, 200)
		self.assertTrue(self.issue_token(manager_client))
