"""Tool registry: the `ai_tools` hook (G-105) and static checks of the code (B-10)."""

import ast
import re
from pathlib import Path
from unittest.mock import patch

import frappe

import platform_core
from platform_core.ai.tests.base import DOCTYPE, MANAGER, USER_A, USER_B, AiTestCase

HOOK = "platform_core.ai.tests.sample_tools.declare"
APP_ROOT = Path(platform_core.__file__).parent
LAYER = APP_ROOT / "ai"

PROVIDER_LIBRARIES = (
	"anthropic|openai|google\\.generativeai|google\\.genai|genai|vertexai|mistralai|cohere|ollama|groq|"
	"litellm|langchain\\w*|llama_index|together|replicate|huggingface_hub|transformers"
)


def with_sample_tools():
	"""Adds the sample tools to the hook. The patch is process-wide and covers the request thread too."""
	original = frappe.get_hooks

	def get_hooks(hook=None, *args, **kwargs):
		if hook == "ai_tools":
			return [HOOK]
		return original(hook, *args, **kwargs)

	return patch.object(frappe, "get_hooks", get_hooks)


# Tests outside this layer that use it on purpose. A new one is added here by name.
OUTSIDE_TESTS = (
	"cc_114_sandbox.py",
	"cc_114_stand_ins.py",
	"cc_p253_site_sandbox.py",
	"test_ai_record_rule_denials.py",
	"test_cc_107.py",
	"test_cc_111.py",
	"test_cc_114.py",
	"test_cc_115.py",
	"test_cc_116.py",
	"test_cc_117.py",
	"test_cc_119.py",
	"test_cc_121.py",
	"test_cc_124.py",
	"test_cc_126.py",
	"test_cc_127.py",
	"test_cc_129.py",
	"test_cc_178.py",
	"test_cc_179.py",
	"cc_179_support.py",
	"test_cc_207.py",
	"test_cc_208.py",
	"test_cc_p324.py",
	"test_cc_p360.py",
	"test_cc_p364.py",
	"test_cc_p365.py",
	"test_cc_p366.py",
	"test_cc_p367.py",
	"test_cc_p368.py",
	"test_cc_p369.py",
	"test_cc_p718.py",
	"test_mod_01.py",
	"test_request_language.py",
	"test_sdk.py",
)


def python_files(root: Path, *, tests: bool):
	for path in sorted(root.rglob("*.py")):
		if tests or "tests" not in path.relative_to(root).parts:
			yield path


def disallowed_manifest_ai_references(source_text: str) -> list[str]:
	"""Return any AI reference in `api/app_modules.py` outside `app_tool_references`."""
	offenders: list[str] = []
	package_parts = ["platform_core", "api"]
	for node in ast.walk(ast.parse(source_text)):
		if isinstance(node, ast.Import):
			for alias in node.names:
				if alias.name == "platform_core.ai" or alias.name.startswith("platform_core.ai."):
					offenders.append(alias.name)
		elif isinstance(node, ast.ImportFrom):
			module_name = node.module or ""
			if node.level:
				base_parts = package_parts[: max(0, len(package_parts) - node.level + 1)]
				module_name = ".".join(base_parts + ([module_name] if module_name else []))
			for alias in node.names:
				imported = f"{module_name}.{alias.name}" if module_name else alias.name
				if (
					imported == "platform_core.ai" or imported.startswith("platform_core.ai.")
				) and imported != "platform_core.ai.registry.app_tool_references":
					offenders.append(imported)
		elif (
			isinstance(node, ast.Attribute)
			and node.attr == "ai"
			and isinstance(node.value, ast.Name)
			and node.value.id == "platform_core"
		):
			offenders.append("platform_core.ai")
		elif isinstance(node, ast.Constant) and isinstance(node.value, str):
			if "platform_core.ai" in node.value:
				offenders.append(node.value)
	return offenders


class TestAiToolsHook(AiTestCase):
	def tool_names(self, client) -> set[str]:
		return {tool["name"] for tool in self.rpc(client, "tools/list").json["result"]["tools"]}

	def test_valid_declarations_are_listed_and_invalid_ones_are_left_out(self):
		client = self.login(USER_A)

		with with_sample_tools():
			names = self.tool_names(client)

		self.assertIn("plt_count_records", names)
		self.assertIn("plt_set_title", names)
		for invalid in (
			"write_without_preview",
			"with_confirm_field",
			"loose_arguments",
			"Bad Name",
			"no_handler",
		):
			self.assertFalse([name for name in names if invalid in name], invalid)

	def test_role_limited_tool_is_hidden_and_denied(self):
		client = self.login(USER_A)
		manager = self.login(MANAGER)

		with with_sample_tools():
			names_user = self.tool_names(client)
			names_manager = self.tool_names(manager)
			denied = self.call_tool(client, "plt_manager_only", {})

		self.assertNotIn("plt_manager_only", names_user)
		self.assertIn("plt_manager_only", names_manager)
		self.assert_denied(denied, "role_required")
		self.assertEqual(self.last_log(tool="plt_manager_only").deny_reason, "role_required")

	def test_app_read_tool_runs_with_the_users_permissions(self):
		self.make_record(USER_A)
		self.make_record(USER_A)
		self.make_record(USER_B)
		client = self.login(USER_A)

		with with_sample_tools():
			result = self.call_tool(client, "plt_count_records", {})

		self.assertEqual(result["structuredContent"]["count"], 2)
		self.assertEqual(self.last_log(tool="plt_count_records").tool_class, "app")

	def test_app_write_tool_goes_through_preview_and_approval(self):
		name = self.make_record(USER_A, title="Eski")
		client = self.login(USER_A)

		with with_sample_tools():
			proposal = self.call_tool(client, "plt_set_title", {"name": name, "title": "Yeni"})[
				"structuredContent"
			]
			unchanged = frappe.db.get_value(DOCTYPE, name, "title")
			shown = self.human(client, "GET", "get_proposal", query={"proposal_id": proposal["proposal_id"]})
			outcome = self.approve_both(client, proposal["proposal_id"]).json["message"]

		self.assertEqual(proposal["status"], "approval_required")
		self.assertEqual(unchanged, "Eski")
		self.assertTrue(shown.json["message"]["destructive"])
		self.assertTrue(shown.json["message"]["billable"])
		self.assertTrue(outcome["executed"], outcome)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "title"), "Yeni")

	def test_read_tool_cannot_leave_a_write_behind(self):
		name = self.make_record(USER_A, title="Eski")
		client = self.login(USER_A)

		with with_sample_tools():
			result = self.call_tool(client, "plt_sneaky_write", {})

		self.assertFalse(result["isError"], result)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "title"), "Eski")

	def test_failed_app_write_stays_unknown_and_hides_the_raw_error(self):
		name = self.make_record(USER_A, title="Eski")
		client = self.login(USER_A)

		with with_sample_tools():
			proposal = self.call_tool(client, "plt_failing_write", {"name": name, "title": "Yeni"})[
				"structuredContent"
			]
			outcome = self.approve(client, proposal["proposal_id"]).json["message"]
			again = self.call_tool(client, "plt_set_title", {"name": name, "title": "Baska"})

		self.assertFalse(outcome["executed"])
		self.assertEqual(outcome["proposal"]["result"], "unknown")
		self.assertEqual(outcome["proposal"]["error"], "internal_error")
		self.assert_denied(again, "unresolved_unknown")

	def test_unknown_tool_is_logged(self):
		client = self.login(USER_A)

		response = self.rpc(client, "tools/call", {"name": "call_method", "arguments": {}})

		self.assertEqual(response.status_code, 404)
		# The unknown name itself is not stored. The row carries the fixed deny reason.
		log = self.last_log(deny_reason="unknown_tool")
		self.assertEqual((log.decision, log.tool), ("denied", None))

	def test_app_write_tool_is_denied_for_another_users_record(self):
		name = self.make_record(USER_A, title="Eski")
		client_b = self.login(USER_B)

		with with_sample_tools():
			result = self.call_tool(client_b, "plt_set_title", {"name": name, "title": "Yeni"})

		self.assert_denied(result, "permission")

	def test_sample_tool_is_listed_when_its_app_is_installed(self):
		from platform_core.ai import registry

		frappe.set_user(USER_A)
		with (
			with_sample_tools(),
			patch.object(frappe.local, "yz_tools", None, create=True),
		):
			names = {tool["name"] for tool in registry.definitions()}

		self.assertIn("plt_count_records", names)
		self.assertIn("plt_set_title", names)

	def test_uninstalled_app_tool_is_not_listed_while_builtin_tools_remain(self):
		from platform_core.ai import registry

		frappe.set_user(USER_A)
		with (
			with_sample_tools(),
			patch.object(frappe.local, "yz_tools", None, create=True),
			patch.object(frappe, "get_installed_apps", return_value=["frappe"]),
			patch.object(registry, "_report_once") as report,
		):
			names = {tool["name"] for tool in registry.definitions()}

		self.assertNotIn("plt_count_records", names)
		self.assertNotIn("plt_set_title", names)
		self.assertIn("plt_search_doctypes", names)
		self.assertEqual(names, {tool.name for tool in registry.builtin_tools() if tool.visible()})
		report.assert_called_once()
		self.assertEqual(report.call_args.args[0], "ai_tools: platform_core is not installed on this site")

	def test_uninstalled_app_declaration_function_is_not_called(self):
		from platform_core.ai import registry

		frappe.set_user(USER_A)
		with (
			with_sample_tools(),
			patch.object(frappe.local, "yz_tools", None, create=True),
			patch.object(frappe, "get_installed_apps", return_value=["frappe"]),
			patch.object(registry, "_report_once") as report,
			patch(HOOK) as declare,
			patch.object(frappe, "get_attr", wraps=frappe.get_attr) as get_attr,
		):
			registry.definitions()

		report.assert_called_once()
		declare.assert_not_called()
		self.assertNotIn(HOOK, [call.args[0] for call in get_attr.call_args_list])


class TestToolDefinitionMeta(AiTestCase):
	"""A tool definition carries its billable flag and the roles it needs (G-84)."""

	def make_tool(self, **fields):
		from platform_core.ai import registry
		from platform_core.ai.tests.sample_tools import CountArguments, count_records

		return registry.AiTool("plt_meta_probe", "A probe tool.", CountArguments, count_records, "app", **fields)

	def test_read_tool_without_roles_is_not_billable_and_needs_no_role(self):
		from platform_core.ai import registry

		meta = self.make_tool().definition()["_meta"]

		self.assertEqual(meta, {registry.META_BILLABLE: False, registry.META_REQUIRED_ROLES: []})

	def test_roles_are_listed_in_sorted_order(self):
		from platform_core.ai import registry

		meta = self.make_tool(kind="write", roles=("Zeta Role", "Alpha Role")).definition()["_meta"]

		self.assertEqual(meta[registry.META_REQUIRED_ROLES], ["Alpha Role", "Zeta Role"])
		self.assertIs(meta[registry.META_BILLABLE], False)

	def test_tool_registered_as_billable_is_billable(self):
		from platform_core.ai import registry
		from platform_core.ai.tests import sample_tools

		declaration = next(entry for entry in sample_tools.declare() if entry["name"] == "set_title")
		tool = registry.build_app_tool("platform_core", declaration, set())

		self.assertIs(tool.definition()["_meta"][registry.META_BILLABLE], True)

	def test_every_listed_tool_carries_the_meta_object(self):
		from platform_core.ai import registry

		with with_sample_tools():
			tools = self.rpc(self.login(MANAGER), "tools/list").json["result"]["tools"]

		names = {tool["name"] for tool in tools}
		self.assertTrue({"plt_search_doctypes", "plt_create_document", "plt_set_title"} <= names, names)
		for tool in tools:
			meta = tool["_meta"]
			self.assertEqual(sorted(meta), sorted([registry.META_BILLABLE, registry.META_REQUIRED_ROLES]))
			self.assertIsInstance(meta[registry.META_BILLABLE], bool, tool["name"])
			self.assertEqual(meta[registry.META_REQUIRED_ROLES], sorted(meta[registry.META_REQUIRED_ROLES]))
			self.assertTrue(all(isinstance(role, str) for role in meta[registry.META_REQUIRED_ROLES]))


class TestStaticRules(AiTestCase):
	def test_no_model_provider_library_in_the_app(self):
		pattern = re.compile(rf"^\s*(?:import|from)\s+(?:{PROVIDER_LIBRARIES})\b", re.MULTILINE)
		offenders = [
			str(path) for path in python_files(APP_ROOT, tests=True) if pattern.search(path.read_text())
		]
		pyproject = (APP_ROOT.parent / "pyproject.toml").read_text()
		declared = re.findall(rf'"\s*(?:{PROVIDER_LIBRARIES})\s*[~=<>!"\[]', pyproject)

		self.assertEqual(offenders, [])
		self.assertEqual(declared, [])

	# The rule "no model name in code" is enforced by the project's AI readiness gate
	# (`dev/bin/ai-readiness`, rule `model`). A test here would have to spell model names itself.

	def test_layer_code_does_not_bypass_permissions(self):
		# CC-P400: assistant_core_adapter.py reads and switches off Frappe Assistant Core's tool settings.
		rules = {
			r"ignore_permissions": {"store.py"},
			r"frappe\.get_all\(|frappe\.db\.get_all\(": {"store.py", "assistant_core_adapter.py"},
			r"frappe\.db\.sql": set(),
			r"frappe\.qb\b": {"agent_token.py", "store.py"},
			r"frappe\.db\.(get_value|set_value|exists|delete)\(": {"store.py", "assistant_core_adapter.py"},
			r"\b(eval|exec)\(|subprocess|os\.system|safe_exec|run_server_script": set(),
			r"frappe\.get_attr\(": {"registry.py", "assistant_core_adapter.py"},
		}
		offenders = []
		for path in python_files(LAYER, tests=False):
			text = path.read_text()
			for pattern, allowed in rules.items():
				if re.search(pattern, text) and path.name not in allowed:
					offenders.append(f"{path.name}: {pattern}")

		self.assertEqual(offenders, [])

	def test_module_boundaries(self):
		imports = re.compile(r"^\s*(?:from|import)\s+platform_core\.(\w+)", re.MULTILINE)
		# `api` holds public endpoint modules. The gap analysis test checks which of them are used.
		# The shared boundary gate also checks that callers use only identity's public API.
		# This set must stay aligned with `platform_core.ai` dependencies in `dev/module-boundaries.json`.
		allowed = {"ai", "model_gateway", "access", "api", "identity", "privacy", "shell", "session_storage"}
		outward = {
			f"{path.name}: {module}"
			for path in [*python_files(LAYER, tests=True), APP_ROOT / "api" / "ai.py"]
			for module in imports.findall(path.read_text())
			if module not in allowed
		}
		inward = [
			str(path)
			for path in python_files(APP_ROOT, tests=True)
			if LAYER not in path.parents
			# `api/ai.py` and its test file belong to this layer (see `path_owners` in the boundary file).
			# The module manifest endpoint (G-103) lists the visible tools through `app_tool_references`,
			# the layer's only export to it. Its test patches the layer's registry (AJA-7149).
			and path
			not in (
				# The SDK is the public door that other apps use to reach this layer.
				APP_ROOT / "sdk" / "__init__.py",
				# It names the shared translation context as text and imports nothing.
				APP_ROOT / "model_gateway" / "maintenance.py",
				APP_ROOT / "api" / "ai.py",
				APP_ROOT / "api" / "test_ai.py",
				APP_ROOT / "api" / "app_modules.py",
				APP_ROOT / "api" / "test_app_modules.py",
			)
			and re.search(r"platform_core\.ai|from platform_core import ai", path.read_text())
			# The hooks file and the shell's test of it name this layer's hook paths as text.
			# So does the app-level test of the retention delete, which joins this layer and the gateway,
			# and the guest probe test, which checks the order of the auth hooks.
			and path.name
			not in (
				"hooks.py",
				"test_shell_hooks.py",
				"test_ai_retention_entries.py",
				"test_guest_probe.py",
				"test_cc_p363.py",
				*OUTSIDE_TESTS,
			)
		]

		self.assertEqual(outward, set())
		self.assertEqual(inward, [])
		self.assertEqual(
			disallowed_manifest_ai_references((APP_ROOT / "api" / "app_modules.py").read_text()),
			[],
		)

	def test_hooks_are_registered(self):
		self.assertIn("platform_core.ai.agent_token.authenticate_request", frappe.get_hooks("auth_hooks"))
		self.assertIn("platform_core.ai.oauth.authenticate_request", frappe.get_hooks("auth_hooks"))
		self.assertIn("platform_core.ai.setup.disable_builtin_mcp", frappe.get_hooks("after_migrate"))
		self.assertFalse(frappe.get_hooks("scheduler_events", app_name="platform_core"))

	def test_every_field_of_the_layer_doctypes_has_a_description(self):
		for doctype in ("PLT AI Action Log", "PLT AI Action Proposal", "PLT MCP Call Budget"):
			# The AI reads the DocType's own description first (D-9, the AI readiness gate).
			self.assertTrue((frappe.get_meta(doctype).description or "").strip(), doctype)
			for field in frappe.get_meta(doctype).fields:
				if field.fieldtype not in ("Section Break", "Column Break", "Tab Break"):
					self.assertTrue(field.description, f"{doctype}.{field.fieldname}")

	def test_log_is_append_only(self):
		log = frappe.get_all("PLT AI Action Log", limit=1, pluck="name")
		if not log:
			client = self.login(USER_A)
			self.call_tool(client, "plt_search_doctypes", {})
			log = frappe.get_all("PLT AI Action Log", limit=1, pluck="name")
		doc = frappe.get_doc("PLT AI Action Log", log[0])
		doc.decision = "allowed" if doc.decision == "denied" else "denied"

		self.assertRaises(frappe.PermissionError, doc.save, ignore_permissions=True)
		self.assertRaises(frappe.PermissionError, frappe.delete_doc, "PLT AI Action Log", log[0], force=True)


class TestContract(AiTestCase):
	"""The tool schema in the contract and the running tool registry must match (SZ-3)."""

	CONTRACT = APP_ROOT.parents[2] / "contracts" / "platform_core-ai.openapi.yaml"

	def setUp(self):
		super().setUp()
		if not self.CONTRACT.exists():
			self.skipTest(f"Contract file is missing in this environment: {self.CONTRACT}")
		import yaml

		self.contract = yaml.safe_load(self.CONTRACT.read_text())

	def test_tool_names_classes_and_arguments_match_the_contract(self):
		from platform_core.ai import registry

		shared = self.contract["x-mcp-schemas"]
		declared = {}
		for tool in self.contract["x-mcp-tools"]:
			schema = tool["inputSchema"]
			if "$ref" in schema:
				schema = shared[schema["$ref"].rsplit("/", 1)[-1]]
			declared[tool["name"]] = (
				" ".join(tool["description"].split()),
				tool["class"],
				sorted(schema.get("properties", {})),
				sorted(schema.get("required", [])),
				bool(tool["annotations"].get("readOnlyHint")),
				tool["_meta"],
			)
		actual = {
			tool.name: (
				tool.description,
				tool.tool_class,
				sorted(tool.input_schema["properties"]),
				sorted(tool.input_schema.get("required", [])),
				tool.kind == "read",
				tool.definition()["_meta"],
			)
			for tool in registry.builtin_tools()
		}

		self.assertEqual(actual, declared)

	def test_result_schemas_match_the_contract(self):
		from platform_core.ai import registry

		published = self.contract["x-mcp-results"]
		declared = {
			tool["name"]: published[tool["outputSchema"]["$ref"].rsplit("/", 1)[-1]]
			for tool in self.contract["x-mcp-tools"]
		}
		frappe.set_user(MANAGER)
		actual = {tool.name: tool.output_schema for tool in registry.builtin_tools()}

		self.assertEqual(actual, declared)
		self.assertNotIn(None, actual.values())

	def test_every_endpoint_of_the_contract_is_whitelisted_with_its_method(self):
		for path, operations in self.contract["paths"].items():
			function = frappe.get_attr(path.lstrip("/"))
			self.assertIn(function, frappe.whitelisted, path)
			allowed = [
				method.lower() for method in frappe.allowed_http_methods_for_whitelisted_func[function]
			]
			self.assertEqual(sorted(operations), sorted(allowed), path)
			for operation in operations.values():
				self.assertTrue(operation["summary"] and operation["description"], path)

	def test_deny_reasons_used_in_code_are_in_the_contract(self):
		declared = set(self.contract["components"]["schemas"]["DenyReason"]["enum"])
		used = set()
		for path in python_files(LAYER, tests=False):
			text = path.read_text()
			used |= set(re.findall(r'ToolDenied\(\s*"(\w+)"', text))
			used |= set(re.findall(r'deny_reason="(\w+)"', text))
			used |= set(re.findall(r'_den(?:y|ied)\(\w+, "(\w+)"', text))

		self.assertLessEqual(used, declared)
		self.assertGreater(len(used), 10)
