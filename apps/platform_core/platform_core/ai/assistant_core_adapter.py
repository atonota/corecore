# SPDX-License-Identifier: MIT
"""Site binding of the read-only Frappe Assistant Core gate (CC-P400).

The rules live in `assistant_core_gate`. This module gives them the site:

1. `declare` is an `ai_tools` entry. While the gate is open, it lends FAC's read tool to the core's
   MCP endpoint as `plt_fac_get_document`. Sign-in, the call allowance, the permission check and the
   "AI Action Log" row are then the same as for every other core tool.
2. `guard_request` runs in `auth_hooks`. FAC's own HTTP entries (its MCP endpoint, its OAuth client
   registration and its chat) answer 404 for every user, because their sign-in and log rules differ
   from the core's. The denial of a known user is written to the "AI Action Log".
3. `apply_settings` runs after FAC's install and after every migration. It switches off every FAC
   tool outside `READ_TOOLS`, so the Python, SQL and write tools are closed before the gate opens.

FAC's code is reached only by dotted path. The core does not require FAC. Without it, or without
the site setting `assistant_core_read_gate`, the gate stays closed and nothing changes.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe import _

from platform_core.ai import access
from platform_core.ai import assistant_core_gate as gate_rules
from platform_core.ai import fields as field_rules
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.tools import envelope
from platform_core.ai.tools.read import readable_meta

SETTING = "assistant_core_read_gate"
TOOL_SETTING_DOCTYPE = "FAC Tool Configuration"
REGISTRY_PATH = "frappe_assistant_core.core.tool_registry.get_tool_registry"
PLUGIN_MANAGER_PATH = "frappe_assistant_core.utils.plugin_manager.get_plugin_manager"
METHOD_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
# FAC pages and discovery documents. The discovery documents name FAC's own MCP endpoint.
CLOSED_PATHS = (
	"/copilot",
	"/.well-known/oauth-protected-resource",
	"/.well-known/oauth-authorization-server",
)


class SiteAssistantCore:
	"""The FAC app installed on this site. Every call goes through FAC's public tool registry."""

	def version(self) -> str | None:
		if gate_rules.FAC_APP not in (frappe.get_installed_apps() or []):
			return None
		return getattr(frappe.get_module(gate_rules.FAC_APP), "__version__", None)

	def tool_infos(self) -> dict[str, Any]:
		"""Every tool of FAC's enabled plugins, switched on or off, by name."""
		return dict(frappe.get_attr(PLUGIN_MANAGER_PATH)().get_all_tools())

	def tool_switches(self) -> dict[str, bool]:
		switches = dict.fromkeys(self.tool_infos(), True)
		if frappe.db.table_exists(TOOL_SETTING_DOCTYPE):
			# FAC names a setting row by its tool name. The gate reads the switches of every tool, so the
			# check runs with the system's view, not the caller's.
			# list-limit: one setting row per FAC tool, a fixed catalogue of the installed app.
			for row in frappe.get_all(TOOL_SETTING_DOCTYPE, fields=["name", "enabled"]):
				switches[row.name] = bool(row.enabled)
		return switches

	def run(self, tool: str, arguments: dict[str, Any]) -> Any:
		try:
			return frappe.get_attr(REGISTRY_PATH)().execute_tool(tool, arguments)
		except (PermissionError, ValueError):
			# FAC raises the built-in errors when its own tool settings or checks refuse the call.
			raise gate_rules.GateDenied("upstream_refused") from None


def _enabled() -> bool:
	return bool(frappe.conf.get(SETTING))


def _clean_record(doctype: str, record: dict) -> dict:
	return field_rules.clean(record, readable_meta(doctype))


def _check_read(doctype: str, name: str) -> None:
	readable_meta(doctype)
	frappe.get_doc(doctype, name).check_permission("read")


def gate(assistant_core: gate_rules.AssistantCore | None = None) -> gate_rules.AssistantCoreGate:
	return gate_rules.AssistantCoreGate(
		assistant_core or SiteAssistantCore(),
		enabled=_enabled,
		clean_record=_clean_record,
		check_read=_check_read,
	)


def declare() -> list[dict]:
	"""`ai_tools` entry. It declares no tool while the read gate is closed."""
	# One list literal, so that the AI readiness gate can read the declaration.
	declarations = [
		{
			"name": "fac_get_document",
			"description": (
				"Get one document through Frappe Assistant Core, read only. "
				"Fields the user may not read are left out."
			),
			"arguments": "platform_core.ai.tools.read.GetDocumentArguments",
			"kind": "read",
			"handler": "platform_core.ai.assistant_core_adapter.get_document",
		}
	]
	if not gate().tools():
		declarations.clear()
	return declarations


def get_document(doctype: str, name: str) -> dict:
	"""Handler of `plt_fac_get_document`. The MCP layer logs the call and its result."""
	try:
		answer = gate().call("get_document", {"doctype": doctype, "name": name})
	except gate_rules.GateDenied as denial:
		raise ToolDenied(denial.code, _denial_text(denial.code)) from None
	document, cut = envelope.fit_document(answer["document"], envelope.MAX_RESULT_BYTES)
	return envelope.stamp({"document": document, "truncated": cut}, f"Frappe Assistant Core: {doctype}")


def _denial_text(code: str) -> str:
	if code == "python_tool_closed":
		return _("Python tools are closed on this gate.", context=CONTEXT)
	if code == "sql_tool_closed":
		return _("SQL tools are closed on this gate.", context=CONTEXT)
	if code == "write_tool_closed":
		return _("Write tools are closed on this gate.", context=CONTEXT)
	if code == "upstream_refused":
		return _("The record could not be read.", context=CONTEXT)
	return _("The Assistant Core gate is closed.", context=CONTEXT)


def is_assistant_core_request(path: str, form: dict) -> bool:
	if any(path == closed or path.startswith(closed + "/") for closed in CLOSED_PATHS):
		return True
	methods = [path[len(prefix) :] for prefix in METHOD_PREFIXES if path.startswith(prefix)]
	methods.append(form.get("cmd"))
	return any(isinstance(method, str) and method.startswith(gate_rules.FAC_APP + ".") for method in methods)


def guard_request() -> None:
	"""`auth_hooks` entry: FAC's own HTTP entries are closed. External apps use the core's MCP endpoint."""
	request = getattr(frappe.local, "request", None)
	if request is None or not is_assistant_core_request(getattr(request, "path", "") or "", frappe.form_dict):
		return
	if access.principal() != access.GUEST:
		access.record_denial("auth", "assistant_core_endpoint_closed")
	frappe.throw(_("The page or record was not found.", context="platform_core.access"), frappe.DoesNotExistError)


def apply_settings(app_name: str | None = None) -> None:
	"""After FAC's install and every migration: every FAC tool outside `READ_TOOLS` is switched off."""
	if app_name not in (None, gate_rules.FAC_APP) or gate_rules.FAC_APP not in frappe.get_installed_apps():
		return
	if not frappe.db.table_exists(TOOL_SETTING_DOCTYPE):
		return
	site = SiteAssistantCore()
	infos = site.tool_infos()
	for tool in gate(site).tools_to_close():
		if frappe.db.exists(TOOL_SETTING_DOCTYPE, tool):
			frappe.db.set_value(TOOL_SETTING_DOCTYPE, tool, "enabled", 0)
			continue
		plugin = getattr(infos.get(tool), "plugin_name", None) or "core"
		# Install and migration run as Administrator, so the normal permission check passes.
		frappe.get_doc(doctype=TOOL_SETTING_DOCTYPE, tool_name=tool, plugin_name=plugin, enabled=0).insert()
	frappe.cache.delete_value("fac_tool_registry_configs")
