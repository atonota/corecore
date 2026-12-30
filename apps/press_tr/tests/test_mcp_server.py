# SPDX-License-Identifier: AGPL-3.0
"""G-27: the commercial press_tr MCP server.

Acceptance (AJA-2499):
- Tools run only as the separate service account.
- Requests are accepted only from allowed networks.
- A commercial tool returns only a preview while confirm is false.
- Every tool call is written to the history (PTR MCP Call).

The test needs no Frappe install: ``frappe`` and ``frappe_mcp`` are replaced with stubs, so it
also runs outside the Press container. All names and addresses are made-up examples.
"""

import ast
import datetime
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

SERVICE_USER = "mcp-agent@example.test"
COMMERCIAL_TOOLS = {"install_app", "uninstall_app", "change_app_plan", "change_site_plan"}
ALL_TOOLS = {
	"list_marketplace_apps",
	"get_app_plans",
	"install_app",
	"uninstall_app",
	"change_app_plan",
	"change_site_plan",
	"get_invoices",
	"get_upcoming_invoice",
	"get_team",
	"get_balance_transactions",
	"get_agent_job_status",
}


class Refused(Exception):
	pass


class Invalid(Exception):
	pass


class FakeMCP:
	def __init__(self, name):
		self.name = name
		self.tools = {}
		self.handled = []

	def handle(self, request, response):
		self.handled.append((request, response))
		return response

	def tool(self, **_kwargs):
		def decorate(fn):
			self.tools[fn.__name__] = fn
			return fn

		return decorate


def fake_modules():
	frappe = ModuleType("frappe")
	frappe.AuthenticationError = Refused
	frappe.PermissionError = Refused
	frappe.ValidationError = Invalid
	frappe.DoesNotExistError = Invalid
	frappe._ = lambda text, context=None: text

	def throw(message, exc=Invalid, title=None):
		raise exc(message)

	frappe.throw = throw
	frappe.whitelisted = {}

	def whitelist(**options):
		def decorate(fn):
			frappe.whitelisted[fn.__name__] = options
			return fn

		return decorate

	frappe.whitelist = whitelist
	frappe.request = SimpleNamespace(method="POST")
	frappe.session = SimpleNamespace(user=SERVICE_USER)
	frappe.local = SimpleNamespace(request_ip="10.20.0.5")
	frappe.conf = {
		"press_tr_mcp_service_user": SERVICE_USER,
		"press_tr_mcp_allowed_networks": ["10.20.0.0/24"],
		"press_tr_mcp_allowed_teams": ["team-a"],
	}
	frappe.users = {
		SERVICE_USER: {"enabled": 1, "user_type": "System User", "roles": ["System Manager"]},
		"Administrator": {"enabled": 1, "user_type": "System User", "roles": ["System Manager"]},
		"member@example.test": {"enabled": 1, "user_type": "Website User", "roles": []},
	}
	frappe.settings = {"enable_mcp": 1}
	frappe.get_cached_value = lambda doctype, name, field: frappe.users.get(name, {}).get(field)
	frappe.get_roles = lambda user=None: frappe.users.get(user, {}).get("roles", [])
	frappe.get_value = lambda doctype, name, field: frappe.settings.get(field)
	frappe.logs = []
	frappe.docs = {}
	frappe.records = {}

	def get_doc(doctype, name=None):
		if isinstance(doctype, dict):
			record = dict(doctype)
			doc = SimpleNamespace(flags=SimpleNamespace(ignore_permissions=False))

			def insert(ignore_permissions=False):
				doc.flags.ignore_permissions = ignore_permissions
				frappe.logs.append(record)

			doc.insert = insert
			frappe.last_inserted_doc = doc
			return doc
		return frappe.docs[(doctype, name)]

	frappe.get_doc = get_doc
	frappe.get_all = Mock(side_effect=lambda doctype, **kwargs: frappe.records.get(doctype, []))
	frappe.db = SimpleNamespace(
		commit=Mock(),
		rollback=Mock(),
		exists=lambda doctype, name: isinstance(name, str) and (doctype, name) in frappe.docs,
		get_value=Mock(return_value=None),
	)

	class Document:
		def __init__(self, new=True):
			self.is_new = lambda: new

	frappe.model = ModuleType("frappe.model")
	frappe.model.document = ModuleType("frappe.model.document")
	frappe.model.document.Document = Document

	frappe_mcp = ModuleType("frappe_mcp")
	frappe_mcp.MCP = FakeMCP
	werkzeug = ModuleType("werkzeug")
	werkzeug.Response = SimpleNamespace
	return frappe, frappe_mcp, werkzeug


class McpServerTest(unittest.TestCase):
	def setUp(self):
		self.frappe, frappe_mcp, werkzeug = fake_modules()
		patcher = patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				"frappe.model": self.frappe.model,
				"frappe.model.document": self.frappe.model.document,
				"frappe_mcp": frappe_mcp,
				"werkzeug": werkzeug,
			},
		)
		patcher.start()
		self.addCleanup(patcher.stop)
		for name in [
			name for name in sys.modules if name.startswith(("press_tr.mcp", "press_tr.press_tr_mcp"))
		]:
			sys.modules.pop(name)
		import press_tr.mcp as server

		self.server = server
		self.site = SimpleNamespace(
			install_app=Mock(),
			uninstall_app=Mock(return_value="job-2"),
			change_plan=Mock(),
			team="team-a",
			plan="old",
			status="Active",
			apps=[SimpleNamespace(app="frappe"), SimpleNamespace(app="crm_tr")],
		)
		self.team = SimpleNamespace(name="team-a", get_upcoming_invoice=Mock(return_value=None))
		self.subscription = SimpleNamespace(
			name="sub-1",
			team="team-a",
			document_type="Marketplace App",
			document_name="crm_tr",
			plan="crm-free",
			enabled=1,
			save=Mock(),
		)
		self.frappe.docs[("Site", "demo.example.test")] = self.site
		self.frappe.docs[("Team", "team-a")] = self.team
		self.frappe.docs[("Subscription", "sub-1")] = self.subscription
		self.frappe.docs[("Marketplace App", "crm_tr")] = SimpleNamespace(name="crm_tr", status="Published")
		self.frappe.docs[("Marketplace App Plan", "crm-pro")] = SimpleNamespace(
			name="crm-pro", app="crm_tr", enabled=1
		)
		self.frappe.docs[("Site Plan", "business")] = SimpleNamespace(name="business")

	def tools(self):
		self.server.serve_request()
		return self.server.mcp.tools

	# Service account

	def test_route_is_a_post_only_endpoint_that_needs_a_login(self):
		# The AI readiness gate sees only frappe.whitelist, not frappe_mcp's register().
		self.assertEqual(self.frappe.whitelisted, {"serve_request": {"methods": ["POST"]}})
		self.assertEqual(self.server.mcp.name, "press-tr-mcp")

	def test_an_allowed_request_is_passed_to_the_mcp_server(self):
		response = self.server.serve_request()
		self.assertEqual(self.server.mcp.handled, [(self.frappe.request, response)])

	def test_a_refused_request_does_not_reach_the_mcp_server(self):
		self.frappe.local.request_ip = "192.0.2.10"
		with self.assertRaises(Refused):
			self.server.serve_request()
		self.assertEqual(self.server.mcp.handled, [])

	def test_mcp_sources_parse_on_python_3_12(self):
		# Bandit and Semgrep run on Python 3.12 in CI. The Press image runs Python 3.14.
		for path in sorted((APP / "press_tr/mcp").glob("*.py")):
			with self.subTest(path=path.name):
				ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 12))

	def test_tools_run_only_as_the_configured_service_account(self):
		self.assertEqual(set(self.tools()), ALL_TOOLS)
		for user in ("Administrator", "member@example.test", "Guest"):
			with self.subTest(user=user):
				self.frappe.session.user = user
				with self.assertRaises(Refused):
					self.server.serve_request()

	def test_built_in_accounts_cannot_be_configured_as_the_service_account(self):
		for built_in in ("Administrator", "Guest"):
			with self.subTest(user=built_in):
				self.frappe.conf["press_tr_mcp_service_user"] = built_in
				self.frappe.session.user = built_in
				with self.assertRaises(Refused):
					self.server.serve_request()

	def test_handler_refuses_when_no_service_account_is_configured(self):
		del self.frappe.conf["press_tr_mcp_service_user"]
		with self.assertRaises(Refused):
			self.server.serve_request()

	def test_service_account_must_be_an_enabled_system_manager_system_user(self):
		for change in (
			{"enabled": 0},
			{"user_type": "Website User"},
			{"roles": ["Press Member"]},
		):
			with self.subTest(change=change):
				self.frappe.users[SERVICE_USER] = {
					"enabled": 1,
					"user_type": "System User",
					"roles": ["System Manager"],
					**change,
				}
				with self.assertRaises(Refused):
					self.server.serve_request()

	def test_handler_refuses_when_press_mcp_is_disabled(self):
		self.frappe.settings["enable_mcp"] = 0
		with self.assertRaises(Refused):
			self.server.serve_request()

	# Allowed networks

	def test_requests_from_outside_the_allowed_networks_are_refused(self):
		for address in ("10.20.1.5", "203.0.113.9", "", None, "not-an-address"):
			with self.subTest(address=address):
				self.frappe.local.request_ip = address
				with self.assertRaises(Refused):
					self.server.serve_request()

	def test_an_empty_or_malformed_allowlist_refuses_every_request(self):
		for configured in ([], "", 123, True, {"10.20.0.0/24": 1}, [123, None]):
			with self.subTest(configured=configured):
				self.frappe.conf["press_tr_mcp_allowed_networks"] = configured
				with self.assertRaises(Refused):
					self.server.serve_request()

	def test_an_allowlist_given_as_text_is_read_as_a_list(self):
		self.frappe.conf["press_tr_mcp_allowed_networks"] = "192.0.2.0/28, 10.20.0.5"
		self.server.serve_request()
		self.frappe.local.request_ip = "192.0.2.20"
		with self.assertRaises(Refused):
			self.server.serve_request()

	def test_a_refused_request_is_written_to_the_history(self):
		self.frappe.local.request_ip = "203.0.113.9"
		with self.assertRaises(Refused):
			self.server.serve_request()
		self.assertEqual(self.frappe.logs[-1]["status"], "Refused")
		self.assertEqual(self.frappe.logs[-1]["request_ip"], "203.0.113.9")
		self.frappe.db.commit.assert_called()

	def test_a_refused_customer_leaves_no_identity_or_address_in_the_history(self):
		# A signed-in customer can reach the route. The history is not a store of customer data.
		self.frappe.session.user = "member@example.test"
		self.frappe.local.request_ip = "203.0.113.9"
		with self.assertRaises(Refused):
			self.server.serve_request()
		row = self.frappe.logs[-1]
		self.assertEqual(row["status"], "Refused")
		self.assertEqual(row["user"], "")
		self.assertEqual(row["request_ip"], "")
		self.assertNotIn("member@example.test", json.dumps(row))
		self.assertNotIn("203.0.113.9", json.dumps(row))

	def test_a_refused_staff_account_is_written_with_identity_and_address(self):
		self.frappe.session.user = "Administrator"
		with self.assertRaises(Refused):
			self.server.serve_request()
		self.assertEqual(self.frappe.logs[-1]["user"], "Administrator")
		self.assertEqual(self.frappe.logs[-1]["request_ip"], "10.20.0.5")

	def test_history_rows_cannot_be_edited_or_deleted(self):
		from press_tr.press_tr_mcp.doctype.ptr_mcp_call.ptr_mcp_call import PTRMCPCall

		PTRMCPCall(new=True).validate()
		with self.assertRaises(Refused):
			PTRMCPCall(new=False).validate()
		with self.assertRaises(Refused):
			PTRMCPCall(new=False).on_trash()

	# Tool results

	def test_install_app_reports_the_agent_job_or_that_the_app_is_already_installed(self):
		tools = self.tools()
		self.site.install_app.return_value = "job-42"
		started = tools["install_app"](site="demo.example.test", app="crm_tr", confirm=True)
		self.assertEqual((started["status"], started["job"]), ("triggered", "job-42"))
		# Press starts no job and returns None when the app is already on the site.
		self.site.install_app.return_value = None
		skipped = tools["install_app"](site="demo.example.test", app="crm_tr", confirm=True)
		self.assertEqual((skipped["status"], skipped["job"]), ("already_installed", None))

	def test_install_app_runs_in_the_team_of_the_site(self):
		# Press reads the buying team from frappe.local.team(). The service account has no team.
		tools = self.tools()
		seen = []
		self.site.install_app.side_effect = lambda app, plan: seen.append(self.frappe.local.team().name)
		tools["install_app"](site="demo.example.test", app="crm_tr", plan="crm-pro", confirm=True)
		self.assertEqual(seen, ["team-a"])
		self.assertFalse(hasattr(self.frappe.local, "team"))

	def test_install_app_needs_a_published_app(self):
		tools = self.tools()
		for status in ("Draft", "In Review", "Rejected", "Disabled"):
			with self.subTest(status=status):
				self.frappe.docs[("Marketplace App", "crm_tr")].status = status
				for confirm in (False, True):
					with self.assertRaises(Invalid):
						tools["install_app"](site="demo.example.test", app="crm_tr", confirm=confirm)
		self.site.install_app.assert_not_called()

	def test_a_disabled_app_plan_is_refused(self):
		tools = self.tools()
		self.frappe.docs[("Marketplace App Plan", "crm-pro")].enabled = 0
		for confirm in (False, True):
			with self.subTest(confirm=confirm):
				with self.assertRaises(Invalid):
					tools["install_app"](
						site="demo.example.test", app="crm_tr", plan="crm-pro", confirm=confirm
					)
				with self.assertRaises(Invalid):
					tools["change_app_plan"](subscription="sub-1", new_plan="crm-pro", confirm=confirm)
		self.site.install_app.assert_not_called()
		self.subscription.save.assert_not_called()

	def test_change_app_plan_does_not_turn_a_disabled_subscription_on(self):
		tools = self.tools()
		self.subscription.enabled = 0
		for confirm in (False, True):
			with self.subTest(confirm=confirm), self.assertRaises(Invalid):
				tools["change_app_plan"](subscription="sub-1", new_plan="crm-pro", confirm=confirm)
		self.assertEqual(self.subscription.enabled, 0)
		self.assertEqual(self.subscription.plan, "crm-free")
		self.subscription.save.assert_not_called()

	def test_change_app_plan_leaves_the_enabled_flag_alone(self):
		tools = self.tools()
		self.subscription.enabled = True
		tools["change_app_plan"](subscription="sub-1", new_plan="crm-pro", confirm=True)
		self.assertIs(self.subscription.enabled, True)

	def test_read_tools_return_dates_as_json_text(self):
		# frappe_mcp calls json.dumps without default=str. A date object would break the result.
		tools = self.tools()
		self.frappe.records["Invoice"] = [
			{
				"name": "INV-001",
				"total": 1200.5,
				"period_start": datetime.date(2026, 12, 1),
				"period_end": datetime.date(2026, 12, 31),
				"due_date": None,
			}
		]
		invoices = tools["get_invoices"](team="team-a")
		self.assertEqual(json.loads(json.dumps(invoices)), invoices)
		self.assertEqual(invoices[0]["period_start"], "2026-12-01")
		self.assertEqual(invoices[0]["total"], 1200.5)
		self.assertIsNone(invoices[0]["due_date"])
		self.frappe.db.get_value.return_value = {
			"name": "job-1",
			"status": "Success",
			"start": datetime.datetime(2026, 12, 8, 9, 30, 0),
			"end": None,
		}
		job = tools["get_agent_job_status"](job="job-1")
		self.assertEqual(json.loads(json.dumps(job)), job)
		self.assertEqual(job["start"], "2026-12-08 09:30:00")
		self.assertIsNone(job["end"])

	# Preview without confirm

	def test_commercial_tools_only_preview_without_confirm(self):
		tools = self.tools()
		previews = {
			"install_app": tools["install_app"](site="demo.example.test", app="crm_tr", plan="crm-pro"),
			"uninstall_app": tools["uninstall_app"](site="demo.example.test", app="crm_tr"),
			"change_app_plan": tools["change_app_plan"](subscription="sub-1", new_plan="crm-pro"),
			"change_site_plan": tools["change_site_plan"](site="demo.example.test", plan="business"),
		}
		self.assertEqual(set(previews), COMMERCIAL_TOOLS)
		for name, preview in previews.items():
			with self.subTest(tool=name):
				self.assertTrue(preview["preview"])
				self.assertTrue(preview["requires_confirm"])
				self.assertEqual(preview["action"], name)
		self.site.install_app.assert_not_called()
		self.site.change_plan.assert_not_called()
		self.subscription.save.assert_not_called()
		self.assertEqual(self.subscription.plan, "crm-free")

	def test_commercial_tools_run_only_with_confirm_true(self):
		tools = self.tools()
		tools["install_app"](site="demo.example.test", app="crm_tr", plan="crm-pro", confirm="true")
		self.site.install_app.assert_not_called()
		tools["install_app"](site="demo.example.test", app="crm_tr", plan="crm-pro", confirm=True)
		self.site.install_app.assert_called_once_with("crm_tr", "crm-pro")
		tools["change_site_plan"](site="demo.example.test", plan="business", confirm=True)
		self.site.change_plan.assert_called_once_with("business")
		tools["change_app_plan"](subscription="sub-1", new_plan="crm-pro", confirm=True)
		self.assertEqual(self.subscription.plan, "crm-pro")
		self.subscription.save.assert_called_once_with()

	def test_site_plan_change_reports_a_missing_card(self):
		# CC-P220: the Site rule keeps a trial plan and answers with the payment form.
		self.site.change_plan.return_value = {"card_required": True, "plan_changed": False}
		answer = self.tools()["change_site_plan"](site="demo.example.test", plan="business", confirm=True)
		self.assertEqual(answer["status"], "card_required")

	def test_app_plan_must_belong_to_the_app(self):
		tools = self.tools()
		self.frappe.docs[("Marketplace App Plan", "crm-pro")].app = "other_app"
		with self.assertRaises(Invalid):
			tools["install_app"](site="demo.example.test", app="crm_tr", plan="crm-pro", confirm=True)
		with self.assertRaises(Invalid):
			tools["change_app_plan"](subscription="sub-1", new_plan="crm-pro", confirm=True)
		self.site.install_app.assert_not_called()
		self.subscription.save.assert_not_called()

	def test_tools_reject_filter_expressions_and_invalid_names(self):
		tools = self.tools()
		bad_inputs = (
			("get_app_plans", {"app": ["like", "%"]}),
			("get_app_plans", {"app": ""}),
			("get_invoices", {"team": ["!=", ""]}),
			("get_invoices", {"team": "   "}),
			("get_upcoming_invoice", {"team": {"name": "team-a"}}),
			("get_agent_job_status", {"job": {"status": "Success"}}),
			("install_app", {"site": ["in", ["demo.example.test"]], "app": "crm_tr"}),
			("install_app", {"site": "demo.example.test", "app": "crm_tr", "plan": ["!=", ""]}),
			("change_site_plan", {"site": "demo.example.test", "plan": "x" * 141}),
		)
		for tool_name, kwargs in bad_inputs:
			with self.subTest(tool=tool_name, kwargs=kwargs), self.assertRaises(Invalid):
				tools[tool_name](**kwargs)

	def test_read_tools_bound_limits_and_format_upcoming_invoice(self):
		tools = self.tools()
		tools["list_marketplace_apps"](limit=0)
		self.assertEqual(self.frappe.get_all.call_args.kwargs["limit_page_length"], 1)
		tools["list_marketplace_apps"](limit=True)
		self.assertEqual(self.frappe.get_all.call_args.kwargs["limit_page_length"], 20)
		tools["get_app_plans"](app="crm_tr")
		self.assertEqual(self.frappe.get_all.call_args.kwargs["limit_page_length"], 20)
		self.assertIsNone(tools["get_upcoming_invoice"](team="team-a"))
		self.team.get_upcoming_invoice.return_value = SimpleNamespace(
			name="INV-001",
			currency="TRY",
			total=1200,
			period_start="2026-12-01",
			period_end=None,
		)
		self.assertEqual(
			tools["get_upcoming_invoice"](team="team-a"),
			{
				"name": "INV-001",
				"currency": "TRY",
				"total": 1200,
				"period_start": "2026-12-01",
				"period_end": None,
			},
		)

	# History

	def test_every_tool_call_is_written_to_the_history(self):
		tools = self.tools()
		self.frappe.logs.clear()
		self.frappe.db.get_value.return_value = {"status": "Success"}
		calls = [
			("list_marketplace_apps", {}),
			("get_app_plans", {"app": "crm_tr"}),
			("install_app", {"site": "demo.example.test", "app": "crm_tr", "plan": "crm-pro"}),
			("uninstall_app", {"site": "demo.example.test", "app": "crm_tr"}),
			("change_app_plan", {"subscription": "sub-1", "new_plan": "crm-pro", "confirm": True}),
			("change_site_plan", {"site": "demo.example.test", "plan": "business"}),
			("get_invoices", {"team": "team-a"}),
			("get_upcoming_invoice", {"team": "team-a"}),
			("get_team", {"team": "team-a"}),
			("get_balance_transactions", {"team": "team-a"}),
			("get_agent_job_status", {"job": "job-1"}),
		]
		self.assertEqual({name for name, _arguments in calls}, ALL_TOOLS)
		for name, arguments in calls:
			tools[name](**arguments)
		self.assertEqual([log["tool"] for log in self.frappe.logs], [name for name, _arguments in calls])
		for log in self.frappe.logs:
			with self.subTest(tool=log["tool"]):
				self.assertEqual(log["doctype"], "PTR MCP Call")
				self.assertEqual(log["user"], SERVICE_USER)
				self.assertEqual(log["request_ip"], "10.20.0.5")
				self.assertIsInstance(json.loads(log["arguments"]), dict)
		statuses = {log["tool"]: log["status"] for log in self.frappe.logs}
		self.assertEqual(statuses["install_app"], "Preview")
		self.assertEqual(statuses["change_app_plan"], "Done")
		self.assertEqual(statuses["list_marketplace_apps"], "Done")
		self.assertFalse(self.frappe.last_inserted_doc.flags.ignore_permissions)

	def test_a_failed_tool_call_rolls_back_and_redacts_secrets_before_committing_history(self):
		tools = self.tools()
		self.site.install_app.side_effect = Invalid("install failed")
		with self.assertRaises(Invalid):
			tools["install_app"](site="demo.example.test", app="crm_tr", plan="crm-pro", confirm=True)
		self.frappe.db.rollback.assert_called_once()
		self.assertEqual(self.frappe.logs[-1]["status"], "Failed")
		self.assertIn("Invalid", self.frappe.logs[-1]["error"])
		self.frappe.db.commit.assert_called()
		# The fixture texts sit in plain names so that the scanner does not read them as real credentials.
		sensitive_text = "top-fixture-text"
		header_text = "scheme a:b"
		with self.assertRaises(TypeError):
			tools["list_marketplace_apps"](api_secret=sensitive_text, authorization=header_text)
		recorded_args = json.loads(self.frappe.logs[-1]["arguments"])
		self.assertNotIn(sensitive_text, self.frappe.logs[-1]["arguments"])
		self.assertNotIn(header_text, self.frappe.logs[-1]["arguments"])
		self.assertEqual(recorded_args["api_secret"], "[REDACTED]")
		self.assertEqual(recorded_args["authorization"], "[REDACTED]")

	def test_history_doctype_is_described_and_closed_to_edits_and_ai_writes(self):
		from press_tr import hooks

		path = APP / "press_tr/press_tr_mcp/doctype/ptr_mcp_call/ptr_mcp_call.json"
		doc = json.loads(path.read_text())
		self.assertEqual(doc["name"], "PTR MCP Call")
		self.assertTrue(all(field.get("description") for field in doc["fields"]))
		for permission in doc["permissions"]:
			with self.subTest(role=permission["role"]):
				self.assertFalse(
					permission.get("write") or permission.get("delete") or permission.get("create")
				)
		self.assertIn("Press TR MCP", (APP / "press_tr/modules.txt").read_text().splitlines())
		self.assertIn("PTR MCP Call", hooks.ai_write_closed_doctypes)

	def test_contract_names_the_registered_route(self):
		path = APP.parents[1] / "contracts/press_tr.openapi.yaml"
		if not path.exists():
			# The Press container copies the contract next to the tests.
			path = APP / "tests/press_tr.openapi.yaml"
		route = f"/api/method/press_tr.mcp.{self.server.serve_request.__name__}:"
		self.assertIn(route, [line.strip() for line in path.read_text(encoding="utf-8").splitlines()])


if __name__ == "__main__":
	unittest.main()
