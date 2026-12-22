# SPDX-License-Identifier: MIT
"""G-85: a refusal of the access rules on the AI tool layer is written to the AI action log.

`test_surface_matrix.py` shows that the MCP tools give the decision of the list and the record
under `PLT Access Rule` (G-121). These tests close the last item of section 6 of
`docs/decisions/0002-ai-layer.md`: every refusal falls to `PLT AI Action Log` as `denied`,
with the user, the agent token identity and the reason of the refusal. The expected codes come
from `contracts/platform_core-ai.openapi.yaml` (D-1).

The test calls the MCP endpoint over HTTP with an agent token only, as an agent does (D-6).
The access module does not import the AI module. The log is read by its document type name.
"""

import json

import frappe
from frappe.tests.test_api import make_request

from platform_core.access.tests.base import (
	DOCTYPE,
	EMPLOYEE_1,
	MANAGER_1,
	MANAGER_2,
	NO_RULE,
	AccessRuleTestCase,
)

MCP_PATH = "/api/method/platform_core.api.ai.mcp"
ISSUE_PATH = "/api/method/platform_core.api.ai.issue_agent_token"
LOG_DOCTYPE = "PLT AI Action Log"
LEVEL_1_FIELD = "salary_amount"
# A salary value that cannot appear by chance in a record name or a date.
SALARY = 58213
SALARY_TEXT = "58213"


class TestAiRecordRuleDenials(AccessRuleTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for name in cls.records.values():
			# Test setup as the administrator: the value is written on purpose without a permission check.
			frappe.db.set_value(DOCTYPE, name, LEVEL_1_FIELD, SALARY, update_modified=False)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def setUp(self):
		super().setUp()
		# Redis counters survive database rollbacks. Each test gets its own request allowance.
		for endpoint in ("platform_core.api.ai.mcp", "platform_core.ai.oauth._verify_bearer"):
			frappe.cache.delete_keys(f"rl:{endpoint}:")
		# Rows written by earlier tests or runs must not satisfy an assertion of this test.
		self.known_logs = set(frappe.get_all(LOG_DOCTYPE, pluck="name"))

	# --- helpers ---

	def post(self, client, path: str, body: dict, headers: dict):
		kwargs = {
			"path": path,
			"method": "POST",
			"headers": {"Accept": "application/json", "Content-Type": "application/json", **headers},
			"data": json.dumps(body),
		}
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def agent_token(self, user: str) -> str:
		"""The user signs in, puts a CSRF token in the session as the desk page does, and gets a token."""
		client = self.login(user)
		sid = client.get_cookie("sid").value
		session = frappe.cache.hget("session", sid)
		session["data"]["csrf_token"] = frappe.generate_hash()
		frappe.cache.hset("session", sid, session)
		response = self.post(client, ISSUE_PATH, {}, {"X-Frappe-CSRF-Token": session["data"]["csrf_token"]})
		self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
		return response.json["message"]["token"]

	def call_tool(self, token: str, name: str, arguments: dict) -> dict:
		"""The agent sends only its token. A request with a session cookie and a token is refused."""
		response = self.post(
			self.anonymous(),
			MCP_PATH,
			{
				"jsonrpc": "2.0",
				"id": 1,
				"method": "tools/call",
				"params": {"name": name, "arguments": arguments},
			},
			{"Authorization": f"Bearer {token}"},
		)
		self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
		self.assertIn("result", response.json, response.json)
		return response.json["result"]

	def new_log(self, **filters) -> dict | None:
		"""The newest log row this test wrote that matches the filters."""
		names = [
			name
			for name in frappe.get_all(LOG_DOCTYPE, filters=filters, pluck="name")
			if name not in self.known_logs
		]
		if not names:
			return None
		return frappe.get_all(
			LOG_DOCTYPE,
			filters={"name": ("in", names)},
			fields=["*"],
			order_by="creation desc, name desc",
			limit=1,
		)[0]

	def assert_denied(self, tool_result: dict, code: str) -> None:
		self.assertTrue(tool_result.get("isError"), tool_result)
		self.assertEqual(tool_result["structuredContent"]["error"]["code"], code, tool_result)
		# A refusal carries no value of the record.
		self.assertNotIn(SALARY_TEXT, json.dumps(tool_result))

	def assert_logged(self, user: str, tool: str, decision: str, deny_reason: str | None = None, **target):
		log = self.new_log(tool=tool, target_doctype=DOCTYPE, **target)
		self.assertIsNotNone(log, f"no {LOG_DOCTYPE} row for {tool} {target}")
		self.assertEqual(log.decision, decision)
		self.assertEqual(log.user, user)
		self.assertEqual(log.principal, "agent_token")
		self.assertEqual(log.stage, "call")
		self.assertEqual(log.tool_class, "read")
		if deny_reason is not None:
			self.assertEqual(log.deny_reason, deny_reason)
		return log

	def get_record(self, user: str, owner: str) -> tuple[dict, str]:
		name = self.records[owner]
		return self.call_tool(
			self.agent_token(user), "plt_get_document", {"doctype": DOCTYPE, "name": name}
		), name

	# --- tests ---

	def test_record_outside_the_own_rule_is_denied_and_logged(self):
		tool_result, name = self.get_record(EMPLOYEE_1, MANAGER_1)

		self.assert_denied(tool_result, "permission")
		self.assert_logged(EMPLOYEE_1, "plt_get_document", "denied", "permission", target_name=name)

	def test_record_of_another_team_is_denied_and_logged(self):
		tool_result, name = self.get_record(MANAGER_2, EMPLOYEE_1)

		self.assert_denied(tool_result, "permission")
		self.assert_logged(MANAGER_2, "plt_get_document", "denied", "permission", target_name=name)

	def test_user_without_a_rule_is_denied_and_logged(self):
		token = self.agent_token(NO_RULE)
		name = self.records[EMPLOYEE_1]

		listed = self.call_tool(
			token, "plt_list_documents", {"doctype": DOCTYPE, "fields": ["name"], "limit": 100}
		)
		single = self.call_tool(token, "plt_get_document", {"doctype": DOCTYPE, "name": name})

		self.assertFalse(listed.get("isError"), listed)
		self.assertEqual(listed["structuredContent"]["documents"], [])
		self.assert_denied(single, "permission")
		self.assert_logged(NO_RULE, "plt_get_document", "denied", "permission", target_name=name)

	def test_level_1_field_inside_the_rule_is_denied_and_logged(self):
		tool_result = self.call_tool(
			self.agent_token(EMPLOYEE_1),
			"plt_list_documents",
			{"doctype": DOCTYPE, "fields": ["name", LEVEL_1_FIELD], "limit": 100},
		)

		self.assert_denied(tool_result, "field_not_permitted")
		self.assert_logged(EMPLOYEE_1, "plt_list_documents", "denied", "field_not_permitted")

	def test_record_inside_the_rule_is_read_and_logged_as_allowed(self):
		"""The control case: the same user and the same tool, with a record the rule gives."""
		tool_result, name = self.get_record(EMPLOYEE_1, EMPLOYEE_1)

		self.assertFalse(tool_result.get("isError"), tool_result)
		self.assertEqual(tool_result["structuredContent"]["document"]["name"], name)
		self.assertNotIn(SALARY_TEXT, json.dumps(tool_result))
		log = self.assert_logged(EMPLOYEE_1, "plt_get_document", "allowed", target_name=name)
		self.assertFalse(log.deny_reason)
