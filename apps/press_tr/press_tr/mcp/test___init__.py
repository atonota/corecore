# SPDX-License-Identifier: AGPL-3.0
import json
import re
from uuid import uuid4

ROUTE = "/api/method/press_tr.mcp.serve_request"
LIST_APPS = json.dumps(
	{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_marketplace_apps"}}
)


class McpAccessTests:
	def test_serve_request_guest_denied(self):
		headers = {"Content-Type": "application/json"}
		self.assertIn(self.exchange("POST", ROUTE, headers, LIST_APPS)[0], {401, 403})

	def test_serve_request_foreign_data_denied(self):
		# A signed-in customer is not the MCP service account, so the request is refused.
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		headers = {**session, "X-Frappe-CSRF-Token": csrf, "Content-Type": "application/json"}
		self.assertIn(self.exchange("POST", ROUTE, headers, LIST_APPS)[0], {401, 403})
