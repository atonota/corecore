# SPDX-License-Identifier: MIT
"""CC-P400 through the real MCP endpoint of the core (D-6).

A fake external client uses an agent token, like an outside AI app. A fake FAC app stands in for
Frappe Assistant Core v3.4.1, because the bench does not install it. The fake returns every column of
the record, so the test shows that the core's field rules cut the answer. The site setting of the
gate is patched on, only for this test.
"""

from unittest.mock import patch

import frappe

from platform_core.ai import assistant_core_adapter as adapter
from platform_core.ai import assistant_core_gate as gate_rules
from platform_core.ai import registry
from platform_core.ai.tests.base import DOCTYPE, USER_A, AiTestCase

TOOL = "plt_fac_get_document"
FAC_ENDPOINT = "/api/method/frappe_assistant_core.api.fac_endpoint.handle_mcp"


class FakeSiteAssistantCore:
	"""Stands in for FAC v3.4.1: the read tool is on, every Python, SQL and write tool is off."""

	calls: list = []

	def version(self):
		return gate_rules.FAC_VERSION

	def tool_infos(self):
		return {}

	def tool_switches(self):
		return {"get_document": True, **dict.fromkeys(gate_rules.CLOSED_TOOLS, False)}

	def run(self, tool, arguments):
		FakeSiteAssistantCore.calls.append(tool)
		row = frappe.db.get_value(arguments["doctype"], arguments["name"], "*", as_dict=True)
		return {"success": True, "data": dict(row)}


class AssistantCoreGateTests(AiTestCase):
	def setUp(self):
		super().setUp()
		FakeSiteAssistantCore.calls = []
		for patcher in (
			patch.object(adapter, "SiteAssistantCore", FakeSiteAssistantCore),
			patch.object(adapter, "_enabled", lambda: True),
			# The bench does not install FAC. Without it the guard changes nothing.
			patch.object(adapter, "_installed", lambda: True),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		registry.clear_tool_cache()
		self.addCleanup(registry.clear_tool_cache)

	def new_logs(self, **filters):
		return [
			name
			for name in frappe.get_all("PLT AI Action Log", filters=filters, pluck="name")
			if name not in self.known_logs
		]

	def test_cc_p400_a_external_read_returns_only_permitted_fields_and_is_logged(self):
		name = self.make_record(USER_A, title="Dis okuma")
		frappe.db.set_value(DOCTYPE, name, "internal_note", "yalniz yonetici")
		frappe.db.set_value(DOCTYPE, name, "access_token", "sahte-deger")
		token = self.issue_token(self.login(USER_A))
		external = self.anonymous()

		listing = self.rpc(external, "tools/list", token=token)
		tool_answer = self.call_tool(external, TOOL, {"doctype": DOCTYPE, "name": name}, token=token)

		self.assertIn(TOOL, [tool["name"] for tool in listing.json["result"]["tools"]])
		self.assertFalse(tool_answer["isError"], tool_answer)
		document = tool_answer["structuredContent"]["document"]
		self.assertEqual(document["title"], "Dis okuma")
		for hidden in ("internal_note", "access_token", "vault_code"):
			self.assertNotIn(hidden, document)
		self.assertEqual(FakeSiteAssistantCore.calls, ["get_document"])
		log = self.last_log(tool=TOOL, target_name=name)
		self.assertEqual((log.decision, log.tool_class, log.principal), ("allowed", "app", "agent_token"))
		self.assertEqual(log.user, USER_A)

	def test_cc_p400_b_python_sql_and_write_calls_are_refused(self):
		token = self.issue_token(self.login(USER_A))
		external = self.anonymous()

		through_core = [
			self.rpc(external, "tools/call", {"name": f"plt_fac_{tool}", "arguments": {}}, token=token)
			for tool in ("run_python_code", "run_database_query", "create_document")
		]
		session = self.login(USER_A)
		through_fac = [
			self.send(
				session,
				"POST",
				FAC_ENDPOINT,
				body={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}},
			)
			for tool in ("run_python_code", "run_database_query", "create_document")
		]

		self.assertEqual([response.status_code for response in through_core], [404, 404, 404])
		self.assertEqual([response.status_code for response in through_fac], [404, 404, 404])
		self.assertEqual(FakeSiteAssistantCore.calls, [])
		self.assertEqual(len(self.new_logs(deny_reason="unknown_tool", decision="denied")), 3)
		self.assertEqual(len(self.new_logs(deny_reason="assistant_core_endpoint_closed", user=USER_A)), 3)
