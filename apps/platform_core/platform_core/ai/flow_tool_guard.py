# SPDX-License-Identifier: MIT
"""CC-P373: a Flow agent gets only Corecore tools.

Flow (Frappe 16.68.0) gives an agent its own code tool `frappe/execute`, site Script tools that run
written Python, and Server tools of the flow server. The flow server asks the site for a tool by name,
and `frappe/flow/daemon/callback.py` `_dispatch` answers "Unknown tool" when the name is not in
`FlowAgent.client_tools`. Every tool list of the agent (`client_tools`, `server_tools`,
`extension_tools`, `has_tool`) reads `FlowAgent._enabled_tool_docs`, so filtering it there keeps every
other tool from the model and from the callback. Saving a Flow Tool or a Flow Agent with such a tool is
refused as well. Frappe and Flow stay unchanged (M-4).

Flow writes its own tools and assistant agent (`sync_builtin_assistant`) at install, migrate, app install
and app uninstall, and in `FlowModel.after_insert` for the first enabled model. Those writes are let
through so the step does not fail; the runtime filter still keeps the tools from the agent. The mark of
such a write is a `frappe.flags` value that only server code sets. `is_system_generated` in a request
proves nothing, so an existing record is judged by its database copy.

A Corecore tool is listed in the `flow_tools` hook by the path of the module that defines it, which is
the path Flow stores in `import_path`. Flow would otherwise call any importable function.
"""

from contextlib import contextmanager

CORECORE_IMPORT_PREFIX = "platform_core."
CORECORE_NAME_PREFIX = "platform_core/"
ALLOWED_TOOL_TYPE = "Imported"
MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch", "in_uninstall")
MODEL_INSERT_FLAG = "corecore_flow_model_insert"
TOOL_DEFINITION_FIELDS = ("type", "import_path", "code", "is_system_generated")
REFUSAL = "Flow may use only Corecore tools. Built-in, Script and Server tools are not allowed."


class FlowToolPolicy:
	"""Decides whether a Flow Tool row is a Corecore tool. It needs no Frappe import."""

	def __init__(self, listed_paths, import_prefix=CORECORE_IMPORT_PREFIX, tool_type=ALLOWED_TOOL_TYPE):
		self._listed_paths = frozenset(listed_paths)
		self._import_prefix = import_prefix
		self._tool_type = tool_type

	def allows(self, tool) -> bool:
		"""Only a code-owned Imported tool whose function platform_core lists in `flow_tools`."""
		if not tool:
			return False
		import_path = tool.get("import_path") or ""
		return (
			tool.get("type") == self._tool_type
			and bool(tool.get("is_system_generated"))
			and (tool.get("name") or "").startswith(CORECORE_NAME_PREFIX)
			and import_path.startswith(self._import_prefix)
			and import_path in self._listed_paths
		)


def _site_policy() -> FlowToolPolicy:
	import frappe

	return FlowToolPolicy(frappe.get_hooks("flow_tools"))


def _flow_writes_its_own_rows() -> bool:
	import frappe

	return any(getattr(frappe.flags, flag, False) for flag in (*MAINTENANCE_FLAGS, MODEL_INSERT_FLAG))


@contextmanager
def _flow_model_insert():
	import frappe

	before = getattr(frappe.flags, MODEL_INSERT_FLAG, False)
	setattr(frappe.flags, MODEL_INSERT_FLAG, True)
	try:
		yield
	finally:
		setattr(frappe.flags, MODEL_INSERT_FLAG, before)


def _switched_off(doc) -> bool:
	"""A form request sends the check as text."""
	return str(doc.get("enabled") or 0) == "0"


def _refuse() -> None:
	import frappe
	from frappe import _

	frappe.throw(_(REFUSAL, context="platform_core.ai"), frappe.PermissionError)


class CorecoreFlowModel:
	"""`extend_doctype_class` of "Flow Model": Flow may write its assistant while a model is inserted."""

	def after_insert(self, *args, **kwargs):
		with _flow_model_insert():
			return super().after_insert(*args, **kwargs)


class CorecoreFlowTool:
	"""`extend_doctype_class` of "Flow Tool": a new or changed tool must be a Corecore tool."""

	def validate(self, *args, **kwargs):
		saved = super().validate(*args, **kwargs)
		if not (_flow_writes_its_own_rows() or self._only_switched_off() or _site_policy().allows(self)):
			_refuse()
		return saved

	def _only_switched_off(self) -> bool:
		"""Any existing tool may be switched off, as long as its definition stays the same."""
		stored = self.get_doc_before_save()
		if not stored or not _switched_off(self):
			return False
		return all((stored.get(key) or None) == (self.get(key) or None) for key in TOOL_DEFINITION_FIELDS)


class CorecoreFlowAgent:
	"""`extend_doctype_class` of "Flow Agent": the agent saves and runs with Corecore tools only."""

	def validate(self, *args, **kwargs):
		saved = super().validate(*args, **kwargs)
		if _flow_writes_its_own_rows():
			return saved
		import frappe

		policy = _site_policy()
		kept = self._kept_tools()
		for row in self.get("tools") or []:
			if row.tool not in kept and not policy.allows(frappe.get_doc("Flow Tool", row.tool)):
				_refuse()
		return saved

	def _kept_tools(self) -> set:
		"""Tools already in the database that a save may leave in place: on an agent owned by code, and
		on any agent being switched off. They never reach the model; see `_enabled_tool_docs`."""
		stored = self.get_doc_before_save()
		if not stored:
			return set()
		# a request must not turn a site agent into a code-owned one while it is switched off
		switched_off = _switched_off(self) and not self.get("is_system_generated")
		if stored.get("is_system_generated") or switched_off:
			return {row.tool for row in stored.get("tools") or []}
		return set()

	def _enabled_tool_docs(self):
		policy = _site_policy()
		for tool_doc in super()._enabled_tool_docs():
			if policy.allows(tool_doc):
				yield tool_doc
