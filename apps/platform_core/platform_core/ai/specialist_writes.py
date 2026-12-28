# SPDX-License-Identifier: MIT
"""Write requests of AI specialists and the conductor (CC-P369).

No specialist writes a record itself. Its write request opens a proposal through
`platform_core.ai.proposals.open_proposal`, and only a human approves it.

- `SpecialistPreviewGuard` makes the preview of a write specialist show the value before and
  after the change. The layer reads the old value from the record itself. A specialist,
  especially an external one, cannot choose what the human sees as the current value.
- `running` marks the time a specialist or the conductor runs inside a request.
  `platform_core.ai.access.require_human` refuses an approval asked in that time.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai.errors import CONTEXT, ToolDenied

if TYPE_CHECKING:
	from platform_core.ai.registry import AiTool

# Attribute of `frappe.local` that names the specialist or the conductor running now.
AGENT_SCOPE_ATTRIBUTE = "yz_agent_scope"
AGENT_CONTEXT = "agent_context"

ValueReader = Callable[[str, str, list[str]], dict[str, Any]]


@contextmanager
def running(agent_name: str) -> Iterator[None]:
	"""Mark that `agent_name` runs. An approval asked meanwhile is refused (CC-P369-C)."""
	local = frappe.local
	previous = getattr(local, AGENT_SCOPE_ATTRIBUTE, None)
	setattr(local, AGENT_SCOPE_ATTRIBUTE, agent_name)
	try:
		yield
	finally:
		setattr(local, AGENT_SCOPE_ATTRIBUTE, previous)


def running_agent() -> str | None:
	"""The name of the specialist or the conductor running now, or None."""
	current = getattr(frappe.local, AGENT_SCOPE_ATTRIBUTE, None)
	return current if isinstance(current, str) and current else None


def read_current_values(doctype: str, name: str, fieldnames: list[str]) -> dict[str, Any]:
	"""Read the stored values of `fieldnames` from the target record as the session user.

	The record is loaded with the same permission check as the built-in update preview. A field
	the user may not read shows `None`. A personal field shows only its mask (G-90).
	"""
	from platform_core.ai import fields
	from platform_core.ai.tools import write

	meta, doc = write._load(doctype, name, "read")
	unknown = sorted({fieldname for fieldname in fieldnames if meta.get_field(fieldname) is None})
	if unknown:
		raise ToolDenied(
			"invalid_preview",
			_("The preview names fields that {0} does not have: {1}", context=CONTEXT).format(
				doctype, ", ".join(unknown)
			),
		)
	can_read = fields.readable(meta)
	return {
		fieldname: write._old_value(meta, doc, fieldname) if fieldname in can_read else None
		for fieldname in fieldnames
	}


class SpecialistPreviewGuard:
	"""Check the preview of a write specialist and fill in the old values from the record."""

	def __init__(self, value_reader: ValueReader) -> None:
		self._read = value_reader

	def apply(self, tool: AiTool, spec: dict) -> dict:
		"""Return `spec` with the record's own old values. Another tool's preview is not changed."""
		if tool.specialist is None or tool.kind != "write":
			return spec
		changes = spec.get("changes")
		if (
			not isinstance(changes, list)
			or not changes
			or not all(self._is_change(change) for change in changes)
		):
			raise ToolDenied(
				"invalid_preview",
				_(
					"The preview of specialist {0} must list each change with a field name and a new value.",
					context=CONTEXT,
				).format(tool.name),
			)
		doctype, name = spec.get("target_doctype"), spec.get("target_name")
		fieldnames = [change["fieldname"] for change in changes]
		# A new record has no old values. For an existing record the layer reads them itself.
		current = self._read(doctype, name, fieldnames) if doctype and name else {}
		spec["changes"] = [{**change, "old": current.get(change["fieldname"])} for change in changes]
		return spec

	@staticmethod
	def _is_change(change: object) -> bool:
		return (
			isinstance(change, dict)
			and isinstance(change.get("fieldname"), str)
			and bool(change["fieldname"].strip())
			and "new" in change
		)


def preview_guard() -> SpecialistPreviewGuard:
	"""The production guard. It reads the old values from the site's records."""
	return SpecialistPreviewGuard(
		lambda doctype, name, fieldnames: read_current_values(doctype, name, fieldnames)
	)


__all__ = [
	"AGENT_CONTEXT",
	"AGENT_SCOPE_ATTRIBUTE",
	"SpecialistPreviewGuard",
	"ToolDenied",
	"preview_guard",
	"read_current_values",
	"running",
	"running_agent",
]
