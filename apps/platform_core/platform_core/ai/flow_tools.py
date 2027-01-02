# SPDX-License-Identifier: MIT
"""CC-P373: the Corecore tool bridge of Flow, listed under the `flow_tools` hook.

Flow writes each listed `@tool` as a locked Imported Flow Tool named `platform_core/<name>`, and
`flow_tool_guard` lets an agent use no other tool. The flow server calls a tool back through
`frappe/flow/daemon/callback.py`, which sets the session owner as the user first (Frappe 16.68.0).

The bridge runs a registered Corecore AI tool through `registry.call_tool`, the path of the panel
assistant: roles, the site AI switch, argument checks and the action log apply unchanged. A read
tool runs with the user's record rights. A write tool only opens a proposal; the record changes
when a person approves it in Corecore. Flow's own confirmation is no approval.
"""

from typing import Any

from frappe.flow.lib.tool import tool

from platform_core.ai.errors import CONTEXT, ToolDenied


def _denied(code: str, message: str) -> dict:
	return {"denied": code, "message": message}


def _text(message: str) -> str:
	from frappe import _

	return _(message, context=CONTEXT)


def _session_problem(ctx) -> dict | None:
	"""The call must run as the signed-in owner of the Flow session, never as a guest."""
	import frappe

	user = getattr(getattr(frappe, "session", None), "user", None)
	if user in (None, "", "Guest") or getattr(ctx, "user", None) != user:
		return _denied("session_user", _text("The tool runs only for the signed-in owner of the Flow session."))
	return None


def _run(kind: str, tool_name: str, arguments: dict | None, ctx) -> Any:
	import frappe

	from platform_core.ai import registry

	problem = _session_problem(ctx)
	if problem:
		return problem
	found = registry.find(tool_name) if isinstance(tool_name, str) else None
	if found is None:
		return _denied("unknown_tool", _text("The requested tool was not found."))
	if found.kind != kind:
		message = (
			"Use corecore_read only with a Corecore read tool."
			if kind == "read"
			else "Use corecore_propose only with a Corecore write tool."
		)
		return _denied("wrong_kind", _text(message))
	try:
		return registry.call_tool(found.name, dict(arguments or {}))
	except ToolDenied as denial:
		return _denied(denial.code, str(denial))
	except frappe.PermissionError:
		# The text of a Frappe error may carry a field value. The answer is a fixed text.
		return _denied("permission", _text("You do not have permission for this action."))


@tool
def corecore_tools(*, ctx) -> Any:
	"""List the Corecore AI tools your roles allow, with their kind and input schema."""
	from platform_core.ai import registry

	return _session_problem(ctx) or registry.definitions()


@tool
def corecore_read(tool: str, arguments: dict | None = None, *, ctx) -> Any:
	"""Run a Corecore read tool with your record rights. `tool` is a name from corecore_tools."""
	return _run("read", tool, arguments, ctx)


@tool
def corecore_propose(tool: str, arguments: dict | None = None, *, ctx) -> Any:
	"""Open a proposal with a Corecore write tool. Nothing changes until a person approves it in Corecore."""
	return _run("write", tool, arguments, ctx)
