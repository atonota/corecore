# SPDX-License-Identifier: MIT
"""CC-P373: a Flow agent gets only Corecore tools.

Flow (Frappe 16.68.0) gives an agent its own code tool `frappe/execute`, site Script tools that run
written Python, and Server tools of the flow server. The flow server asks the site for a tool by name,
and `frappe/flow/daemon/callback.py` `_dispatch` answers "Unknown tool" when the name is not in
`FlowAgent.client_tools`. Every tool list of the agent (`client_tools`, `server_tools`,
`extension_tools`, `has_tool`) reads `FlowAgent._enabled_tool_docs`, so filtering it there keeps every
other tool from the model and from the callback. Saving a Flow Tool or a Flow Agent with such a tool is
refused as well. Frappe and Flow stay unchanged (M-4).

Flow writes its own tools and assistant agent in `after_migrate` (`sync_builtin_assistant`). That write
is let through so the migration does not fail; the runtime filter still keeps those tools from the agent.
"""

CORECORE_IMPORT_PREFIX = "platform_core."
ALLOWED_TOOL_TYPE = "Imported"
MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
REFUSAL = "Flow may use only Corecore tools. Built-in, Script and Server tools are not allowed."


class FlowToolPolicy:
	"""Decides whether a Flow Tool row is a Corecore tool. It needs no Frappe import."""

	def __init__(self, import_prefix=CORECORE_IMPORT_PREFIX, tool_type=ALLOWED_TOOL_TYPE):
		self._import_prefix = import_prefix
		self._tool_type = tool_type

	def allows(self, tool) -> bool:
		"""Only a code-owned Imported tool whose function lives in platform_core."""
		if not tool:
			return False
		return (
			tool.get("type") == self._tool_type
			and bool(tool.get("is_system_generated"))
			and (tool.get("import_path") or "").startswith(self._import_prefix)
		)


def _in_maintenance() -> bool:
	import frappe

	return any(getattr(frappe.flags, flag, False) for flag in MAINTENANCE_FLAGS)


def _refuse() -> None:
	import frappe
	from frappe import _

	frappe.throw(_(REFUSAL, context="platform_core.ai"), frappe.PermissionError)


class CorecoreFlowTool:
	"""`extend_doctype_class` of "Flow Tool": a new or changed tool must be a Corecore tool."""

	def validate(self, *args, **kwargs):
		saved = super().validate(*args, **kwargs)
		if not _in_maintenance() and not FlowToolPolicy().allows(self):
			_refuse()
		return saved


class CorecoreFlowAgent:
	"""`extend_doctype_class` of "Flow Agent": the agent saves and runs with Corecore tools only."""

	def validate(self, *args, **kwargs):
		saved = super().validate(*args, **kwargs)
		if _in_maintenance():
			return saved
		import frappe

		policy = FlowToolPolicy()
		fields = ["type", "import_path", "is_system_generated"]
		for row in self.get("tools") or []:
			if not policy.allows(frappe.db.get_value("Flow Tool", row.tool, fields, as_dict=True)):
				_refuse()
		return saved

	def _enabled_tool_docs(self):
		policy = FlowToolPolicy()
		for tool_doc in super()._enabled_tool_docs():
			if policy.allows(tool_doc):
				yield tool_doc
