# SPDX-License-Identifier: MIT
"""Site binding of the read-only Frappe Assistant Core gate (CC-P400).

The rules live in `assistant_core_gate`. This module gives them the site:

1. `declare` is an `ai_tools` entry. While the gate is open, it lends FAC's read tool to the core's
   MCP endpoint as `plt_fac_get_document`. Sign-in, the call allowance, the permission check and the
   "AI Action Log" row are then the same as for every other core tool.
2. `guard_request` runs in `auth_hooks`. FAC's own HTTP entries (its MCP endpoint, its OAuth client
   registration and its chat) answer 404 for every user, because their sign-in and log rules differ
   from the core's. A FAC function named by any request value or by a method override, and every
   record or method of a FAC DocType, is closed too. A document field whose DocType cannot be read
   closes the request as well. Only Frappe's token method passes. The denial
   of a known user is written to the "AI Action Log".
3. `apply_settings` runs after FAC's install and after every migration. It switches off every FAC
   tool outside `READ_TOOLS`, so the Python, SQL and write tools are closed before the gate opens.

FAC's code is reached only by dotted path. The core does not require FAC. Without it, or without
the site setting `assistant_core_read_gate`, the gate stays closed and nothing changes.
"""

from __future__ import annotations

import json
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
RECORD_PREFIXES = ("/api/resource/", "/api/v1/resource/", "/api/v2/document/", "/api/v2/doctype/")
DOCTYPE_KEYS = ("doctype", "dt")
DOCUMENT_KEYS = ("doc", "docs", "document")
OAUTH_EXCHANGE_METHOD = "frappe.integrations.oauth2.get_token"
# FAC pages and discovery documents, without the leading slash. The discovery documents name FAC's
# own MCP endpoint.
CLOSED_PAGES = (
	"copilot",
	".well-known/oauth-protected-resource",
	".well-known/oauth-authorization-server",
)


class SiteAssistantCore:
	"""The FAC app installed on this site. Every call goes through FAC's public tool registry."""

	def version(self) -> str | None:
		if not _installed():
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
	"""Only 1, "1" and True open the gate. Any other text, such as "0", keeps it closed."""
	gate_setting = frappe.conf.get(SETTING)
	return gate_setting == "1" or (type(gate_setting) in (int, bool) and gate_setting == 1)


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


def _installed() -> bool:
	return gate_rules.FAC_APP in (frappe.get_installed_apps() or [])


def _json(text: str) -> Any:
	if text.lstrip()[:1] not in ("{", "["):
		return None
	try:
		return json.loads(text)
	except ValueError:
		return None


def _values(form: dict) -> tuple[list[str], list[Any]]:
	"""Every text of a request and every DocType its objects name. JSON text counts as its objects."""
	texts, doctypes, pending = [], [], [form]
	while pending:
		part = pending.pop()
		if isinstance(part, str):
			texts.append(part)
			part = _json(part)
		if isinstance(part, dict):
			if "doctype" in part:
				doctypes.append(part["doctype"])
			pending.extend(part.values())
		elif isinstance(part, (list, tuple)):
			pending.extend(part)
	return texts, doctypes


def _doctype_app(doctype: Any) -> str | None:
	if not isinstance(doctype, str) or not doctype:
		return None
	module = frappe.db.get_value("DocType", doctype, "module")
	return (frappe.local.module_app or {}).get(frappe.scrub(module)) if module else None


def _resolved(held: Any) -> bool:
	"""A document field holds one document or a list of them, as objects or JSON text, each with a DocType."""
	held = _json(held) if isinstance(held, str) else held
	documents = held if isinstance(held, list) else [held]
	return all(isinstance(document, dict) and isinstance(document.get("doctype"), str) for document in documents)


def _named_doctypes(path: str, form: dict) -> list[Any]:
	"""DocTypes a request reads, writes or runs a method of: the route, `doctype`, `dt` and every object."""
	names = []
	for prefix in RECORD_PREFIXES:
		if path.startswith(prefix):
			names.append(path[len(prefix) :].partition("/")[0])
	route = path.removeprefix(METHOD_PREFIXES[2])
	if route != path and "/" in route.strip("/"):
		names.append(route.partition("/")[0])
	names.extend(form.get(key) for key in DOCTYPE_KEYS)
	return names + _values(form)[1]


def _runs_assistant_core(text: str) -> bool:
	if text.startswith(gate_rules.FAC_APP + "."):
		return True
	# FAC redirects Frappe's token method to its own code. Raven's phone app needs that method.
	return text != OAUTH_EXCHANGE_METHOD and frappe.override_whitelisted_method(text).startswith(gate_rules.FAC_APP + ".")


def is_assistant_core_request(path: str, form: dict) -> bool:
	page = path.strip("/ ").removesuffix(".html")
	if any(page == closed or page.startswith(closed + "/") for closed in CLOSED_PAGES):
		return True
	# Frappe's v1 API ends the method name at its first slash. v2 routes name a DocType before it.
	methods = [path[len(prefix) :].partition("/")[0] for prefix in METHOD_PREFIXES[:2] if path.startswith(prefix)]
	methods += [path[len(METHOD_PREFIXES[2]) :]] if path.startswith(METHOD_PREFIXES[2]) else []
	# Some Frappe methods run the method that one of their values names, so every value counts.
	if any(_runs_assistant_core(text) for text in [*methods, *_values(form)[0]]):
		return True
	# A document field that names no DocType may hold a FAC record, so the request is closed.
	if not all(_resolved(form[key]) for key in DOCUMENT_KEYS if key in form):
		return True
	return any(_doctype_app(doctype) == gate_rules.FAC_APP for doctype in _named_doctypes(path, form))


def guard_request() -> None:
	"""`auth_hooks` entry: FAC's own HTTP entries are closed. External apps use the core's MCP endpoint."""
	request = getattr(frappe.local, "request", None)
	if request is None or not _installed():
		return
	if not is_assistant_core_request(getattr(request, "path", "") or "", frappe.form_dict):
		return
	if access.principal() != access.GUEST:
		access.record_denial("auth", "assistant_core_endpoint_closed")
	frappe.throw(_("The page or record was not found.", context="platform_core.access"), frappe.DoesNotExistError)


def apply_settings(app_name: str | None = None) -> None:
	"""After FAC's install and every migration: every FAC tool outside `READ_TOOLS` is switched off."""
	if app_name not in (None, gate_rules.FAC_APP) or not _installed():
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
