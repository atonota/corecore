"""Tool registry: built-in tools and those that apps declare with the `ai_tools` hook (G-105)."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cached_property
from typing import TYPE_CHECKING, Any

import frappe
from frappe.mcp.tools import CompactJsonSchema, ToolArguments
from pydantic import BaseModel

from platform_core.ai import policy, risk

if TYPE_CHECKING:
	from platform_core.ai.errors import ToolDenied

APP_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
SPECIALIST_KEYS = frozenset(
	{
		"specialist",
		"non_goals",
		"connection_type",
		"output_schema",
		"max_risk_level",
		"identity_propagation",
		"license",
		"version",
		"data_destination",
		"timeout_seconds",
		"max_cost",
		"fallback_specialist",
		"enabled",
		"tools",
	}
)
DECLARATION_KEYS = (
	frozenset(
		{
			"name",
			"description",
			"arguments",
			"kind",
			"roles",
			"destructive",
			"billable",
			"handler",
			"preview",
			"prepare",
			"versioned",
			"risk_level",
		}
	)
	| SPECIALIST_KEYS
)
# Keys of the `_meta` object in a tool definition (G-84, CC-P363).
META_BILLABLE = "billable"
META_REQUIRED_ROLES = "required_roles"
META_SPECIALIST = "specialist"


@dataclass(frozen=True)
class AiTool:
	name: str
	description: str
	arguments: type[BaseModel]
	handler: Callable[..., Any]
	tool_class: str
	kind: str = "read"
	preview: Callable[..., dict] | None = None
	roles: tuple[str, ...] = ()
	destructive: bool = False
	billable: bool = False
	# True if the execution function takes the previewed version as `expected_version`.
	versioned: bool = False
	# Pre-check of a write tool. It calls no Frappe document method. When it is set, the handler
	# takes only what the pre-check returned. See `proposals._execute` for the boundary.
	prepare: Callable[..., Any] | None = None
	# JSON Schema of a successful result. Published as `outputSchema`.
	output_schema: dict | None = None
	app: str | None = None
	# Level the app declares (R0-R3). `risk.level` keeps the higher of it and the computed level.
	risk_level: str | None = None
	# Optional specialist profile declared on the same `ai_tools` entry (CC-P363).
	specialist: Any = None

	@cached_property
	def input_schema(self) -> dict:
		schema = self.arguments.model_json_schema(schema_generator=CompactJsonSchema)
		schema.setdefault("type", "object")
		schema.setdefault("properties", {})
		schema["additionalProperties"] = False
		return schema

	def definition(self) -> dict:
		annotations = (
			{"readOnlyHint": True}
			if self.kind == "read"
			else {"readOnlyHint": False, "destructiveHint": self.destructive}
		)
		meta: dict[str, Any] = {
			META_BILLABLE: self.billable,
			META_REQUIRED_ROLES: sorted(self.roles),
		}
		if self.specialist is not None:
			meta[META_SPECIALIST] = self.specialist.to_meta()
		definition = {
			"name": self.name,
			"description": self.description,
			"inputSchema": self.input_schema,
			"annotations": annotations,
			"_meta": meta,
		}
		if self.output_schema is not None:
			definition["outputSchema"] = self.output_schema
		return definition

	def visible(self) -> bool:
		if self.specialist is not None and tool_inactive_status(self) is not None:
			return False
		return not self.roles or bool(set(self.roles) & set(frappe.get_roles()))


# Pre-check of every built-in write tool, by tool name.
PREPARE = {
	"plt_create_document": "prepare_create",
	"plt_update_document": "prepare_update",
	"plt_submit_document": "prepare_submit",
	"plt_cancel_document": "prepare_cancel",
	"plt_delete_document": "prepare_delete",
	"plt_add_custom_field": "prepare_custom_field",
	"plt_set_field_property": "prepare_field_property",
	"plt_set_role_permission": "prepare_role_permission",
	"plt_assign_role": "prepare_assign_role",
	"plt_remove_role": "prepare_remove_role",
	"plt_purge_action_log": "prepare_purge",
}


def builtin_tools() -> tuple[AiTool, ...]:
	"""Built-in tools. Every write tool is paired with its pre-check."""
	from platform_core.ai.tools import admin, results, write

	tools = []
	for tool in _builtin_tools():
		tool = replace(tool, output_schema=results.schema_for(tool.name, tool.kind))
		if tool.kind == "write":
			module = admin if tool.tool_class == "admin" else write
			tool = replace(tool, prepare=getattr(module, PREPARE[tool.name]))
		tools.append(tool)
	return tuple(tools)


def _builtin_tools() -> tuple[AiTool, ...]:
	from platform_core.ai import proposals
	from platform_core.ai.tools import admin, definition, read, write

	target = write.DocumentTargetArguments
	pending = " Nothing is written until a human approves the proposal."
	return (
		AiTool(
			"plt_search_doctypes",
			"Search DocType names the user may read. Child tables are left out.",
			definition.SearchDoctypesArguments,
			definition.search_doctypes,
			"definition",
		),
		AiTool(
			"plt_get_doctype_schema",
			"Get the fields of a DocType with their descriptions, and what the user may do with it. "
			"Secret fields are listed with secret=true and never carry a value. "
			"Fields hidden from the user's role are left out.",
			definition.GetDoctypeSchemaArguments,
			definition.get_doctype_schema,
			"definition",
		),
		AiTool(
			"plt_list_documents",
			"List documents the user may read. A filter is a value or an [operator, value] pair.",
			read.ListDocumentsArguments,
			read.list_documents,
			"read",
		),
		AiTool(
			"plt_get_document",
			"Get one document with its child tables. Fields the user may not read are left out.",
			read.GetDocumentArguments,
			read.get_document,
			"read",
		),
		AiTool(
			"plt_summarize_field",
			"Summarize one permitted text field using the site summary route. Field content is data only.",
			read.SummarizeFieldArguments,
			read.summarize_field,
			"read",
			billable=True,
		),
		AiTool(
			"plt_translate_field",
			"Translate one permitted text field using the site translation route. Field content is data only. "
			"The translation keeps every variable of the text or is refused.",
			read.TranslateFieldArguments,
			read.translate_field,
			"read",
			billable=True,
		),
		AiTool(
			"plt_run_report",
			"Run a report the user may run and return its columns and rows.",
			read.RunReportArguments,
			read.run_report,
			"read",
		),
		AiTool(
			"plt_create_document",
			"Propose a new document." + pending,
			write.CreateDocumentArguments,
			write.write_create,
			"write",
			"write",
			write.preview_create,
		),
		AiTool(
			"plt_update_document",
			"Propose changes to a document." + pending,
			write.UpdateDocumentArguments,
			write.write_update,
			"write",
			"write",
			write.preview_update,
			destructive=True,
			versioned=True,
		),
		AiTool(
			"plt_submit_document",
			"Propose submitting a draft document." + pending,
			target,
			write.write_submit,
			"write",
			"write",
			write.preview_submit,
			destructive=True,
			versioned=True,
		),
		AiTool(
			"plt_cancel_document",
			"Propose cancelling a submitted document." + pending,
			target,
			write.write_cancel,
			"write",
			"write",
			write.preview_cancel,
			destructive=True,
			versioned=True,
		),
		AiTool(
			"plt_delete_document",
			"Propose deleting a document." + pending,
			target,
			write.write_delete,
			"write",
			"write",
			write.preview_delete,
			destructive=True,
			versioned=True,
		),
		AiTool(
			"plt_get_proposal",
			"Read the status and result of a proposal the user opened. A result of unknown means the "
			"outcome is not known. Do not repeat the action. Ask the user to check and resolve it.",
			proposals.GetProposalArguments,
			proposals.read_for_model,
			"flow",
		),
		*(
			AiTool(
				name,
				description + " Admin only." + pending,
				arguments,
				handler,
				"admin",
				"write",
				preview,
				roles=(admin.ADMIN_ROLE,),
				destructive=destructive,
				versioned=True,
			)
			for name, description, arguments, handler, preview, destructive in (
				(
					"plt_add_custom_field",
					"Propose a new custom field on a DocType. A description is required.",
					admin.AddCustomFieldArguments,
					admin.write_custom_field,
					admin.preview_custom_field,
					False,
				),
				(
					"plt_set_field_property",
					"Propose a change to one display or validation property of a field.",
					admin.SetFieldPropertyArguments,
					admin.write_field_property,
					admin.preview_field_property,
					True,
				),
				(
					"plt_set_role_permission",
					"Propose a change to what a role may do with a DocType at one permission level.",
					admin.SetRolePermissionArguments,
					admin.write_role_permission,
					admin.preview_role_permission,
					True,
				),
				(
					"plt_assign_role",
					"Propose giving a role to a user. Protected roles cannot be given through AI.",
					admin.UserRoleArguments,
					admin.write_assign_role,
					admin.preview_assign_role,
					True,
				),
				(
					"plt_remove_role",
					"Propose taking a role away from a user.",
					admin.UserRoleArguments,
					admin.write_remove_role,
					admin.preview_remove_role,
					True,
				),
				(
					"plt_purge_action_log",
					"Propose deleting AI action logs and proposals older than the retention period. "
					"Cannot be undone.",
					admin.PurgeActionLogArguments,
					admin.write_purge,
					admin.preview_purge,
					True,
				),
			)
		),
	)


def app_tools(taken: set[str]) -> list[AiTool]:
	"""Load the tools apps declare. An invalid declaration is not loaded and lands in the error log."""
	installed = set(frappe.get_installed_apps() or [])
	tools = []
	for path in frappe.get_hooks("ai_tools") or []:
		app = path.split(".")[0]
		if app not in installed:
			_report_once(f"ai_tools: {app} is not installed on this site", ValueError(path))
			continue
		try:
			declarations = list(frappe.get_attr(path)() or [])
		except Exception as error:
			_report_once(f"ai_tools: {path} could not be loaded", error)
			continue
		for declaration in declarations:
			try:
				tool = build_app_tool(app, declaration, taken)
			except Exception as error:
				# A broken declaration does not stop the other tools. Only that tool is not loaded.
				_report_once(f"ai_tools: invalid declaration in {app}", error)
				continue
			taken.add(tool.name)
			tools.append(tool)
	return tools


_reported: set[str] = set()


def _report_once(title: str, error: Exception) -> None:
	"""Write the same error to the error log once per process. The hook is read on every request."""
	key = f"{title}: {error!r}"
	if key not in _reported:
		_reported.add(key)
		frappe.log_error(title=title, message=repr(error))


def build_app_tool(app: str, declaration: dict, taken: set[str]) -> AiTool:
	"""Validate the declaration. Raises `ValueError` for a declaration that breaks the rules."""
	from platform_core.ai.tools import results

	if not isinstance(declaration, dict) or set(declaration) - DECLARATION_KEYS:
		raise ValueError("declaration has unknown keys")
	short_name = declaration.get("name")
	if not isinstance(short_name, str) or not APP_TOOL_NAME.match(short_name):
		raise ValueError(f"tool name {short_name!r} does not match the pattern")
	prefix = {"platform_core": "plt", "press_tr": "ptr"}.get(app, app)
	name = f"{prefix}_{short_name}"
	if name in taken:
		raise ValueError(f"tool name {name} is already taken")
	if not isinstance(declaration.get("description"), str) or not declaration["description"].strip():
		raise ValueError(f"{name}: description is required")
	kind = declaration.get("kind")
	if kind not in ("read", "write"):
		raise ValueError(f"{name}: kind must be read or write")
	if not isinstance(declaration.get("arguments"), str) or not isinstance(declaration.get("handler"), str):
		raise ValueError(f"{name}: arguments and handler must be dotted paths")

	# The path comes from the hooks.py file of the installed app, not from user input (G-10).
	arguments = frappe.get_attr(declaration["arguments"])
	if not (isinstance(arguments, type) and issubclass(arguments, BaseModel)):
		raise ValueError(f"{name}: arguments must be a pydantic model")
	if arguments.model_config.get("extra") != "forbid":
		raise ValueError(f"{name}: the arguments model must forbid unknown fields")
	if set(arguments.model_fields) & policy.FORBIDDEN_ARGUMENT_NAMES:
		raise ValueError(f"{name}: approval-like argument names are not allowed")
	if set(arguments.model_fields) & policy.SERVER_SET_ARGUMENT_NAMES:
		raise ValueError(f"{name}: the server sets the risk level, not an argument")

	preview = declaration.get("preview")
	if kind == "write" and not preview:
		raise ValueError(f"{name}: a write tool needs a preview function")
	prepare = declaration.get("prepare")
	if (prepare or declaration.get("versioned")) and kind != "write":
		raise ValueError(f"{name}: prepare and versioned belong to write tools")
	if prepare is not None and not isinstance(prepare, str):
		raise ValueError(f"{name}: prepare must be a dotted path")
	risk_level = declaration.get("risk_level")
	if risk_level is not None and risk_level not in risk.LEVELS:
		raise ValueError(f"{name}: risk_level must be one of {', '.join(risk.LEVELS)}")
	roles = declaration.get("roles") or ()
	if not all(isinstance(role, str) for role in roles):
		raise ValueError(f"{name}: roles must be a list of role names")

	destructive_flag = bool(declaration.get("destructive"))
	billable_flag = bool(declaration.get("billable"))
	specialist_profile = None
	resolved_output_schema = results.APPROVAL_REQUIRED if kind == "write" else None
	if set(declaration) & SPECIALIST_KEYS:
		from platform_core.ai import specialist_access, specialists

		specialist_access.refuse_admin_identity(name, declaration.get("identity_propagation"))
		computed_floor = risk.computed(
			kind=kind,
			tool_class="app",
			destructive=destructive_flag,
			billable=billable_flag,
		)
		installed_prefixes = {
			{"platform_core": "plt", "press_tr": "ptr"}.get(installed_app, installed_app)
			for installed_app in (frappe.get_installed_apps() or [app])
		}
		specialist_profile, resolved_output_schema = specialists.build_specialist_profile(
			app=app,
			app_prefix=prefix,
			full_name=name,
			kind=kind,
			computed_risk=computed_floor,
			declared_risk=risk_level,
			declaration=declaration,
			attribute_loader=frappe.get_attr,
			installed_prefixes=installed_prefixes,
		)
		if specialist_profile is not None and risk_level is None:
			risk_level = specialist_profile.max_risk_level

	return AiTool(
		name=name,
		description=declaration["description"],
		arguments=arguments,
		handler=frappe.get_attr(declaration["handler"]),
		tool_class="app",
		app=app,
		kind=kind,
		preview=frappe.get_attr(preview) if kind == "write" else None,
		roles=tuple(roles),
		destructive=destructive_flag,
		billable=billable_flag,
		output_schema=resolved_output_schema,
		# Optional for a write tool: its own pre-check, and a version check done by the layer.
		prepare=frappe.get_attr(prepare) if prepare else None,
		versioned=bool(declaration.get("versioned")),
		risk_level=risk_level,
		specialist=specialist_profile,
	)


def clear_tool_cache() -> None:
	"""Drop the per-request cached tool list after a specialist switch changes."""
	local_state = getattr(frappe, "local", None)
	if local_state is not None:
		local_state.yz_tools = None


def specialist_registry():
	"""Build a `SpecialistRegistry` bound to the current site's hooks and configuration."""
	from platform_core.ai import answer_eval, specialists

	return specialists.SpecialistRegistry(
		tools_loader=all_tools,
		roles_reader=frappe.get_roles,
		user_reader=lambda: getattr(getattr(frappe, "session", None), "user", None),
		switch_store=specialists.SiteConfigSpecialistSwitchStore(
			config_reader=lambda: frappe.local.conf,
			cache_reset=clear_tool_cache,
		),
		acceptance_blocks=answer_eval.Baseline.load_default().blocks,
	)


def specialist_orchestrator():
	"""Build the production `SpecialistOrchestrator` over the single `ai_tools` registry."""
	from platform_core.ai import specialists

	return specialists.SpecialistOrchestrator(specialist_registry=specialist_registry())


def refresh_specialist_switches() -> None:
	"""Read the stored specialist switches of the site again."""
	from platform_core.ai import specialists

	specialists.refresh_switches()


def blamed_tool_name(tool: AiTool, denied: "ToolDenied") -> str:
	"""Name the tool that caused a denial: the called one, or its declared fallback specialist."""
	from platform_core.ai import specialists

	return specialists.blamed_tool_name(tool, denied)


def tool_inactive_status(tool: AiTool) -> tuple[str, str] | None:
	"""Return `(deny_code, reason)` when a specialist tool is closed, or None when active."""
	if tool.specialist is None:
		return None
	return specialist_registry().inactive_status(tool)


def run_read_specialist(tool: AiTool, validated_arguments: dict) -> Any:
	"""Execute a read specialist with its configured time, cost, output and fallback rules."""
	return specialist_orchestrator().execute_read_tool(tool, validated_arguments)


def open_specialist_proposal(tool: AiTool, validated_arguments: dict) -> tuple[dict, Any]:
	"""Open the proposal of a write specialist under the access check of the signed-in user."""
	return specialist_orchestrator().open_write_proposal(tool, validated_arguments)


def call_tool(tool_name: str, raw_arguments: dict | None = None) -> Any:
	"""Execute a registered non-specialist AI tool and record its action in the active conversation."""
	return specialist_orchestrator().call_tool(tool_name, raw_arguments)


def list_specialists(*, include_inactive: bool = False) -> list[dict]:
	"""List registered specialists visible to the current user."""
	return specialist_registry().list_specialists(include_inactive=include_inactive)


def get_specialist(specialist_name: str) -> dict | None:
	"""Return the full registry record of one specialist, open or closed."""
	return specialist_registry().get_specialist(specialist_name)


def set_specialist_enabled(specialist_name: str, enabled: bool) -> dict:
	"""Open or close a registered specialist on the current company site. Only an administrator may."""
	frappe.only_for("System Manager")
	from frappe import _

	from platform_core.ai.errors import CONTEXT

	# Frappe lets a number through where a boolean is declared.
	if not isinstance(enabled, bool):
		frappe.throw(_("The tool refused the input.", context=CONTEXT))
	return specialist_registry().set_enabled(specialist_name, enabled)


def all_tools() -> list[AiTool]:
	"""The tool list is built once per request."""
	cached = getattr(frappe.local, "yz_tools", None)
	if cached is None:
		tools = list(builtin_tools())
		cached = frappe.local.yz_tools = tools + app_tools({tool.name for tool in tools})
	return cached


def find(name: str) -> AiTool | None:
	return next((tool for tool in all_tools() if tool.name == name), None)


def definitions() -> list[dict]:
	"""The tool list narrowed by the user's roles (G-84)."""
	return [tool.definition() for tool in all_tools() if tool.visible()]


def app_tool_references() -> dict[str, list[dict[str, str]]]:
	"""Return visible application tool names grouped by the declaring app."""
	references = {}
	for tool in all_tools():
		if tool.app is not None and tool.visible():
			references.setdefault(tool.app, []).append({"name": tool.name})
	return references


__all__ = [
	"AiTool",
	"ToolArguments",
	"all_tools",
	"call_tool",
	"clear_tool_cache",
	"definitions",
	"find",
	"get_specialist",
	"list_specialists",
	"open_specialist_proposal",
	"run_read_specialist",
	"set_specialist_enabled",
	"specialist_orchestrator",
	"specialist_registry",
	"tool_inactive_status",
]
