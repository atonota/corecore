# SPDX-License-Identifier: MIT
"""Read-only gate to Frappe Assistant Core (CC-P400, docs/decisions/0050-assistant-core-read-gate.md).

Frappe Assistant Core (FAC) is a separate AGPL-3.0 app of the trial site. Its code is not copied
here and the core does not require it. This module holds the rules of the gate and imports no
Frappe code, so its test runs without a bench. `assistant_core_adapter` binds it to the site.

The gate does not use FAC's own HTTP endpoint. That endpoint takes API keys and Frappe OAuth
tokens and writes its own audit log, so its sign-in, permission and log rules differ from the
core's MCP endpoint. An external app therefore calls the core's MCP endpoint. That endpoint signs
the caller in, counts the calls and writes every call to the "AI Action Log". The gate then lends
a fixed list of FAC read tools to it.

Rules:

1. Only the tools in `READ_TOOLS` pass. A Python, SQL or write tool never passes, even if FAC
   offers it.
2. The gate opens only when FAC runs the pinned version and every other FAC tool is switched off
   in FAC's own tool settings. One open Python, SQL or write tool keeps the gate closed.
3. A record that FAC returns is cleaned again with the core's field rules. Only the fields the
   user may read leave the site.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol

FAC_APP = "frappe_assistant_core"
FAC_VERSION = "3.4.1"
FAC_COMMIT = "635f7d304776aeb45358964329f0e852cbcb899e"
FAC_SOURCE = "https://github.com/buildswithpaul/Frappe_Assistant_Core"
FAC_LICENSE = "AGPL-3.0"

# FAC tool name -> short name of the core tool. The core adds its "plt_" prefix.
READ_TOOLS = {"get_document": "fac_get_document"}
# FAC v3.4.1 tools that must be switched off before the gate opens. FAC enables a tool that has no
# setting row, so each of these needs a row with "enabled" off.
PYTHON_TOOLS = frozenset({"run_python_code"})
SQL_TOOLS = frozenset({"run_database_query"})
WRITE_TOOLS = frozenset(
	{
		"create_document",
		"update_document",
		"delete_document",
		"document_action",
		"run_workflow",
		"send_email",
	}
)
CLOSED_TOOLS = PYTHON_TOOLS | SQL_TOOLS | WRITE_TOOLS


class GateDenied(Exception):
	"""The gate refused the call. `code` is a fixed reason for the log."""

	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


class AssistantCore(Protocol):
	"""The installed FAC app, as the gate sees it."""

	def version(self) -> str | None:
		"""The installed version, or None when FAC is not installed."""

	def tool_switches(self) -> dict[str, bool]:
		"""FAC tool name -> enabled, for every tool FAC offers on this site."""

	def run(self, tool: str, arguments: dict[str, Any]) -> Any:
		"""Run a FAC tool as the signed-in user and return its answer."""


@dataclass(frozen=True)
class GateStatus:
	is_open: bool
	reason: str | None = None
	open_tools: tuple[str, ...] = ()


class AssistantCoreGate:
	"""Lends the allowed FAC read tools to the core's MCP endpoint."""

	def __init__(
		self,
		assistant_core: AssistantCore,
		enabled: Callable[[], bool],
		clean_record: Callable[[str, dict], dict],
		check_read: Callable[[str, str], None],
	):
		self.assistant_core = assistant_core
		self.enabled = enabled
		# The core's field rules: they drop every field the user may not read.
		self.clean_record = clean_record
		# The core's record permission check. It raises when the user may not read the record.
		self.check_read = check_read

	def status(self) -> GateStatus:
		if not self.enabled():
			return GateStatus(False, "gate_disabled")
		version = self.assistant_core.version()
		if version is None:
			return GateStatus(False, "not_installed")
		if version != FAC_VERSION:
			return GateStatus(False, "version_not_pinned")
		switches = self.assistant_core.tool_switches()
		missing = sorted(set(READ_TOOLS) - set(switches))
		if missing:
			return GateStatus(False, "read_tool_missing")
		# A closed tool without a setting row is enabled by FAC. It counts as open.
		open_tools = sorted(
			name
			for name in set(switches) | CLOSED_TOOLS
			if name not in READ_TOOLS and switches.get(name, True)
		)
		if open_tools:
			return GateStatus(False, "unsafe_tools_open", tuple(open_tools))
		return GateStatus(True)

	def tools(self) -> dict[str, str]:
		"""FAC tool name -> core short name, only while the gate is open."""
		return dict(READ_TOOLS) if self.status().is_open else {}

	def call(self, tool: str, arguments: dict[str, Any]) -> dict:
		if tool not in READ_TOOLS:
			raise GateDenied(_closed_reason(tool))
		status = self.status()
		if not status.is_open:
			raise GateDenied(status.reason or "gate_closed")
		doctype, name = arguments["doctype"], arguments["name"]
		self.check_read(doctype, name)
		answer = self.assistant_core.run(tool, {"doctype": doctype, "name": name})
		record = answer.get("data") if isinstance(answer, dict) else None
		if not isinstance(record, dict) or answer.get("success") is False:
			raise GateDenied("upstream_refused")
		return {"doctype": doctype, "name": name, "document": self.clean_record(doctype, record)}

	def tools_to_close(self) -> list[str]:
		"""FAC tools whose setting must be switched off: every tool outside `READ_TOOLS`."""
		switches = self.assistant_core.tool_switches()
		return sorted(name for name in set(switches) | CLOSED_TOOLS if name not in READ_TOOLS)


def _closed_reason(tool: str) -> str:
	if tool in PYTHON_TOOLS:
		return "python_tool_closed"
	if tool in SQL_TOOLS:
		return "sql_tool_closed"
	if tool in WRITE_TOOLS:
		return "write_tool_closed"
	return "tool_not_allowed"
