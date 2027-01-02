"""Permission tests of the AI endpoints, one pair per endpoint, as the security gate asks.

`*_guest_denied`: a request without credentials cannot use the endpoint.
`*_foreign_data_denied`: a signed-in user cannot reach another user's protected data through it.
Requests go through Frappe's WSGI application, so authentication runs on the real path.
"""

from io import BytesIO
from unittest.mock import patch

import frappe
from pypdf import PdfWriter

from platform_core.ai.tests.base import DESK_USER, DOCTYPE, MANAGER, USER_A, USER_B, AiTestCase

MCP_METADATA_METHOD = "mcp_resource_metadata"
MCP_RESOURCE = "https://tenant.example.test/api/method/platform_core.api.ai.mcp"
MCP_ISSUER = "https://identity.example.test/realms/platform"
INVOICE_VALUES = {
	"supplier": "Demo Stationery Ltd.",
	"date": "15.12.2026",
	"items": [{"description": "A4 Paper", "quantity": "3", "unit_price": "120,50"}],
}


def make_invoice_draft(values: dict):
	"""Stand-in for the `ai_invoice_draft_maker` hook app: insert an unsubmitted test record as the session user."""
	return frappe.get_doc({"doctype": DOCTYPE, "title": values["supplier"]}).insert()


def hooks_with_draft_maker():
	"""Point the draft hook at the test maker. Every other hook keeps its site value."""
	real_get_hooks = frappe.get_hooks

	def get_hooks(hook=None, *args, **kwargs):
		if hook == "ai_invoice_draft_maker":
			return ["platform_core.api.test_ai.make_invoice_draft"]
		return real_get_hooks(hook, *args, **kwargs)

	return patch.object(frappe, "get_hooks", side_effect=get_hooks)


class TestAiEndpoints(AiTestCase):
	def guest(self, method: str, endpoint: str, body=None, query=None):
		"""Send the request without credentials and return the status code."""
		return self.human(self.anonymous(), method, endpoint, body=body, query=query).status_code

	def proposal_of_a(self) -> tuple[str, str, str]:
		"""Open a proposal as user A. Return the record, the proposal id and its digest."""
		name = self.make_record(USER_A, title="Old")
		client = self.login(USER_A)
		proposal_id = self.propose_update(client, name, title="New")["proposal_id"]
		return name, proposal_id, self.digest_of(client, proposal_id)

	def status_of(self, proposal_id: str) -> tuple:
		return tuple(frappe.db.get_value("PLT AI Action Proposal", proposal_id, ["status", "result"]))

	# --- mcp ---

	def test_mcp_guest_denied(self):
		response = self.rpc(self.anonymous(), "tools/list")

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("tools", response.get_data(as_text=True))

	def test_mcp_foreign_data_denied(self):
		name = self.make_record(USER_A, title="Private to A")

		result = self.call_tool(self.login(USER_B), "plt_get_document", {"doctype": DOCTYPE, "name": name})

		self.assert_denied(result, "permission")
		self.assertNotIn("Private to A", result["content"][0]["text"])

	# --- mcp_resource_metadata ---

	def test_mcp_resource_metadata_guest_denied(self):
		with patch("platform_core.identity.api.mcp_oauth_config", return_value=None):
			response = self.human(self.anonymous(), "GET", MCP_METADATA_METHOD)
		self.assertEqual(response.status_code, 404)
		self.assertEqual(response.get_data(), b"")

	def test_mcp_resource_metadata_foreign_data_denied(self):
		name = self.make_record(USER_A, title="Private to A")
		client = self.login(USER_B)
		query = {
			"name": name,
			"account": USER_A,
			"resource": "https://other.example.test/mcp",
			"issuer": "https://other.example.test/realms/platform",
		}
		with patch(
			"platform_core.identity.api.mcp_oauth_config",
			return_value={"resource": MCP_RESOURCE, "issuer": MCP_ISSUER},
		):
			response = self.human(client, "GET", MCP_METADATA_METHOD, query=query)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(
			response.json,
			{
				"resource": MCP_RESOURCE,
				"authorization_servers": [MCP_ISSUER],
				"scopes_supported": ["mcp"],
				"bearer_methods_supported": ["header"],
			},
		)

	# --- issue_agent_token ---

	def test_issue_agent_token_guest_denied(self):
		self.assertEqual(self.guest("POST", "issue_agent_token", body={}), 403)

	def test_issue_agent_token_foreign_data_denied(self):
		name = self.make_record(USER_A, title="Private to A")
		token = self.issue_token(self.login(USER_B))

		result = self.call_tool(
			self.anonymous(), "plt_get_document", {"doctype": DOCTYPE, "name": name}, token=token
		)

		self.assert_denied(result, "permission")

	# --- list_proposals ---

	def test_list_proposals_guest_denied(self):
		self.assertEqual(self.guest("GET", "list_proposals"), 403)

	def test_list_proposals_foreign_data_denied(self):
		_name, proposal_id, _digest = self.proposal_of_a()

		listed = self.human(self.login(USER_B), "GET", "list_proposals", query={"limit": 100}).json[
			"message"
		]["proposals"]

		self.assertNotIn(proposal_id, [row["proposal_id"] for row in listed])

	# --- list_second_approvals ---

	def r3_awaiting_of_a(self) -> tuple[str, str]:
		"""An R3 proposal of user A that waits for a second approval. Return its id and digest."""
		from platform_core.ai.tests.test_risk_level import with_risk_tools

		name = self.make_record(USER_A, title="Private to A")
		client = self.login(USER_A)
		with with_risk_tools():
			result = self.call_tool(client, "plt_high_declared_note", {"name": name, "title": "New"})
			proposal_id = result["structuredContent"]["proposal_id"]
			digest = self.digest_of(client, proposal_id)
			self.approve(client, proposal_id, digest)
		self.assertEqual(self.status_of(proposal_id)[0], "awaiting_second_approval")
		return proposal_id, digest

	def test_list_second_approvals_guest_denied(self):
		self.r3_awaiting_of_a()

		self.assertEqual(self.guest("GET", "list_second_approvals"), 403)

	def test_list_second_approvals_foreign_data_denied(self):
		proposal_id, digest = self.r3_awaiting_of_a()

		# User B has no write permission on A's record, so A's proposal is not B's to approve.
		response = self.human(self.login(USER_B), "GET", "list_second_approvals", query={"limit": 100})

		self.assertEqual(response.status_code, 200, "Second approvals request failed")
		text = response.get_data(as_text=True)
		self.assertNotIn(proposal_id, text)
		self.assertNotIn(digest, text)
		self.assertNotIn("Private to A", text)

	# --- get_proposal ---

	def test_get_proposal_guest_denied(self):
		_name, proposal_id, _digest = self.proposal_of_a()

		self.assertEqual(self.guest("GET", "get_proposal", query={"proposal_id": proposal_id}), 403)

	def test_get_proposal_foreign_data_denied(self):
		_name, proposal_id, digest = self.proposal_of_a()

		response = self.human(self.login(USER_B), "GET", "get_proposal", query={"proposal_id": proposal_id})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn(digest, response.get_data(as_text=True))

	# --- approve_proposal ---

	def test_approve_proposal_guest_denied(self):
		name, proposal_id, digest = self.proposal_of_a()

		status = self.guest("POST", "approve_proposal", body={"proposal_id": proposal_id, "digest": digest})

		self.assertEqual(status, 403)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "title"), "Old")

	def test_approve_proposal_foreign_data_denied(self):
		name, proposal_id, digest = self.proposal_of_a()

		response = self.approve(self.login(USER_B), proposal_id, digest)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "title"), "Old")
		self.assertEqual(self.status_of(proposal_id)[0], "pending")

	# --- reject_proposal ---

	def test_reject_proposal_guest_denied(self):
		_name, proposal_id, _digest = self.proposal_of_a()

		self.assertEqual(self.guest("POST", "reject_proposal", body={"proposal_id": proposal_id}), 403)
		self.assertEqual(self.status_of(proposal_id)[0], "pending")

	def test_reject_proposal_foreign_data_denied(self):
		_name, proposal_id, _digest = self.proposal_of_a()

		response = self.human(
			self.login(USER_B), "POST", "reject_proposal", body={"proposal_id": proposal_id}
		)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.status_of(proposal_id)[0], "pending")

	# --- ask_conductor ---

	def test_ask_conductor_guest_denied(self):
		self.assertEqual(self.guest("POST", "ask_conductor", body={"message": "List my records."}), 403)

	def test_manage_memory_guest_denied(self):
		self.assertEqual(self.guest("POST", "manage_memory", body={"action": "list"}), 403)

	def test_manage_memory_foreign_data_denied(self):
		"""User B neither sees nor deletes the memory of user A (CC-P393-B)."""
		client_a = self.login(USER_A)
		self.human(client_a, "POST", "manage_memory", body={"action": "enable"})
		saved = self.human(
			client_a, "POST", "manage_memory", body={"action": "save", "text": "Prefer the north warehouse."}
		)
		fact_id = saved.json["message"]["facts"][0]["id"]
		client_b = self.login(USER_B)

		listed = self.human(client_b, "POST", "manage_memory", body={"action": "list"})
		deleted = self.human(client_b, "POST", "manage_memory", body={"action": "delete", "fact_id": fact_id})

		self.assertEqual(listed.status_code, 200)
		self.assertNotIn("north warehouse", listed.get_data(as_text=True))
		self.assertEqual(deleted.status_code, 417)
		own = self.human(client_a, "POST", "manage_memory", body={"action": "list"})
		self.assertIn("north warehouse", own.get_data(as_text=True))

	def test_ask_conductor_foreign_data_denied(self):
		"""The conductor answers as the session user. It never returns another user's record."""
		name = self.make_record(USER_A, title="Private to A")

		response = self.human(
			self.login(USER_B), "POST", "ask_conductor", body={"message": f"Show record {name}."}
		)

		self.assertEqual(response.status_code, 200)
		self.assertNotIn("Private to A", response.get_data(as_text=True))

	# --- propose_invoice_draft ---

	def invoice_file_of_a(self) -> str:
		"""Upload a private PDF as user A. Return the File name."""
		writer, stream = PdfWriter(), BytesIO()
		writer.add_blank_page(width=72, height=72)
		writer.write(stream)
		frappe.set_user(USER_A)
		try:
			source = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": f"invoice-{frappe.generate_hash(length=8)}.pdf",
					"content": stream.getvalue(),
					"is_private": 1,
				}
			).insert()
		finally:
			frappe.set_user("Administrator")
		frappe.db.commit()  # nosemgrep: frappe-request-commit -- test setup, the request reads on another connection
		self.addCleanup(self.drop_file, source.name)
		return source.name

	def drop_file(self, name: str) -> None:
		frappe.set_user("Administrator")
		frappe.delete_doc("File", name, force=True)
		frappe.db.commit()  # nosemgrep: frappe-request-commit -- test cleanup on a test site

	def test_propose_invoice_draft_guest_denied(self):
		file_name = self.invoice_file_of_a()

		self.assertEqual(self.guest("POST", "propose_invoice_draft", body={"file": file_name}), 403)

	def test_propose_invoice_draft_foreign_data_denied(self):
		file_name = self.invoice_file_of_a()

		response = self.human(self.login(USER_B), "POST", "propose_invoice_draft", body={"file": file_name})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("pending_approval", response.get_data(as_text=True))

	# --- approve_invoice_draft ---

	def test_approve_invoice_draft_guest_denied(self):
		before = frappe.db.count(DOCTYPE)

		with hooks_with_draft_maker():
			status = self.guest("POST", "approve_invoice_draft", body={"values": INVOICE_VALUES})

		self.assertEqual(status, 403)
		self.assertEqual(frappe.db.count(DOCTYPE), before)

	def test_approve_invoice_draft_foreign_data_denied(self):
		"""User B cannot aim an approval at user A's record. The draft is a new record of user B."""
		name = self.make_record(USER_A, title="Private to A")

		with hooks_with_draft_maker():
			response = self.human(
				self.login(USER_B),
				"POST",
				"approve_invoice_draft",
				body={"values": {**INVOICE_VALUES, "name": name}},
			)

		self.assertEqual(response.status_code, 200, "Invoice draft approval failed")
		draft = response.json["message"]
		self.addCleanup(self.drop_record, draft["name"])
		self.assertNotEqual(draft["name"], name)
		self.assertNotIn("Private to A", response.get_data(as_text=True))
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, ["title", "owner"]), ("Private to A", USER_A))
		self.assertEqual(frappe.db.get_value(DOCTYPE, draft["name"], ["owner", "docstatus"]), (USER_B, 0))
		self.assertEqual(draft["total"], "361.50")

	# --- resolve_proposal ---

	def unknown_proposal_of_a(self) -> str:
		_name, proposal_id, _digest = self.proposal_of_a()
		frappe.db.set_value(
			"PLT AI Action Proposal", proposal_id, {"status": "consumed", "result": "unknown"}
		)
		return proposal_id

	def test_resolve_proposal_guest_denied(self):
		proposal_id = self.unknown_proposal_of_a()

		status = self.guest(
			"POST", "resolve_proposal", body={"proposal_id": proposal_id, "outcome": "failed"}
		)

		self.assertEqual(status, 403)
		self.assertEqual(self.status_of(proposal_id), ("consumed", "unknown"))

	def test_resolve_proposal_foreign_data_denied(self):
		proposal_id = self.unknown_proposal_of_a()
		body = {"proposal_id": proposal_id, "outcome": "failed"}

		response = self.human(self.login(USER_B), "POST", "resolve_proposal", body=body)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.status_of(proposal_id), ("consumed", "unknown"))

	# --- propose_revert ---

	def applied_proposal_of_a(self) -> tuple[str, str]:
		"""Apply an update as user A. Return the record and the applied proposal's id."""
		name, proposal_id, digest = self.proposal_of_a()
		response = self.approve(self.login(USER_A), proposal_id, digest)
		self.assertTrue(response.json["message"]["executed"], "Update was not executed")
		return name, proposal_id

	def test_propose_revert_guest_denied(self):
		name, proposal_id = self.applied_proposal_of_a()
		before = frappe.db.count("PLT AI Action Proposal")

		status = self.guest("POST", "propose_revert", body={"proposal_id": proposal_id})

		self.assertEqual(status, 403)
		self.assertEqual(frappe.db.count("PLT AI Action Proposal"), before)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "title"), "New")

	def test_propose_revert_foreign_data_denied(self):
		name, proposal_id = self.applied_proposal_of_a()
		before = frappe.db.count("PLT AI Action Proposal")

		response = self.human(self.login(USER_B), "POST", "propose_revert", body={"proposal_id": proposal_id})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("Old", response.get_data(as_text=True))
		self.assertEqual(frappe.db.count("PLT AI Action Proposal"), before)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "title"), "New")

	# --- purge_logs ---

	def test_purge_logs_guest_denied(self):
		before = frappe.db.count("PLT AI Action Log")

		self.assertEqual(self.guest("POST", "purge_logs", body={"dry_run": False}), 403)
		self.assertEqual(frappe.db.count("PLT AI Action Log"), before)

	def test_purge_logs_foreign_data_denied(self):
		"""The log holds every user's actions. A user without the admin role cannot delete or count it."""
		before = frappe.db.count("PLT AI Action Log")

		response = self.human(self.login(USER_A), "POST", "purge_logs", body={"dry_run": False})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("logs", response.get_data(as_text=True))
		self.assertGreaterEqual(frappe.db.count("PLT AI Action Log"), before)

	# --- set_specialist_enabled ---

	def test_set_specialist_enabled_guest_denied(self):
		status = self.guest("POST", "set_specialist_enabled", body={"specialist": "any", "enabled": True})

		self.assertEqual(status, 403)

	def test_set_specialist_enabled_foreign_data_denied(self):
		"""The switch holds for the whole site. A user without the admin role cannot change it."""
		before = frappe.get_site_config(cached=False).get("ai_specialist_switches")

		for user in (USER_A, DESK_USER):
			with self.subTest(user=user):
				response = self.human(
					self.login(user), "POST", "set_specialist_enabled", body={"specialist": "any", "enabled": True}
				)
				self.assertEqual(response.status_code, 403)

		self.assertEqual(frappe.get_site_config(cached=False).get("ai_specialist_switches"), before)
		# A website user is refused before the endpoint runs. The desk user's refusal is logged.
		self.assertEqual(
			self.last_log(tool="set_specialist_enabled", user=DESK_USER).deny_reason, "role_required"
		)

	def test_set_specialist_enabled_unknown_name_is_not_found(self):
		response = self.human(
			self.login(MANAGER), "POST", "set_specialist_enabled", body={"specialist": "no_such_one", "enabled": True}
		)

		self.assertEqual(response.status_code, 404)

	def test_set_specialist_enabled_refuses_a_number(self):
		response = self.human(
			self.login(MANAGER), "POST", "set_specialist_enabled", body={"specialist": "any", "enabled": 1}
		)

		self.assertEqual(response.status_code, 417)
		self.assertEqual(self.last_log(tool="set_specialist_enabled").deny_reason, "invalid_arguments")
