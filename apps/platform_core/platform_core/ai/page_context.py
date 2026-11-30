"""G-88: the context of the open page on a `tools/call` request.

The client may send `params._meta.page_context`. It names the DocType of the page, the open
record and the selected records. The context is an untrusted hint. It never grants a
permission and it never becomes a tool argument. Every record it names needs read permission.
A context that fails any check denies the whole call. A successful result returns the
validated context in `_meta.page_context`.

The context is not stored in the proposal or in the action log. Contract:
contracts/platform_core-ai.openapi.yaml, schema `PageContext`.
"""

from typing import Any

import frappe
from frappe import _

from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.tools.read import readable_meta

KEY = "page_context"
FIELDS = ("doctype", "name", "selected_names")
MAX_NAME_LENGTH = 140
MAX_SELECTED = 200

# Marks a request that sent no context. An explicit null is a context, and it is invalid.
ABSENT = object()


def from_params(params: dict) -> Any:
	"""The raw context of the request, or `ABSENT` when the request sent none."""
	meta = params.get("_meta")
	if not isinstance(meta, dict) or KEY not in meta:
		return ABSENT
	return meta[KEY]


def check(raw: Any) -> dict:
	"""Validate the context and the read permission of every record it names.

	Returns the validated context. The denial texts are fixed. They never carry a record
	name or a field value, so a refused foreign record leaves nothing in the answer.
	"""
	context = _shape(raw)
	doctype = context["doctype"]
	readable_meta(doctype)
	names = ([context["name"]] if "name" in context else []) + context.get("selected_names", [])
	for name in dict.fromkeys(names):
		# A missing record raises DoesNotExistError. The MCP layer answers it with `not_found`.
		if not frappe.has_permission(doctype, "read", doc=name):
			raise ToolDenied(
				"permission", _("You may not read a record in the page context.", context=CONTEXT)
			)
	return context


def _shape(raw: Any) -> dict:
	if not isinstance(raw, dict) or set(raw) - set(FIELDS) or not _is_text(raw.get("doctype")):
		raise _invalid()
	context = {"doctype": raw["doctype"]}
	if "name" in raw:
		if not _is_text(raw["name"]):
			raise _invalid()
		context["name"] = raw["name"]
	if "selected_names" in raw:
		selected = raw["selected_names"]
		if (
			not isinstance(selected, list)
			or len(selected) > MAX_SELECTED
			or not all(_is_text(name) for name in selected)
			or len(set(selected)) != len(selected)
		):
			raise _invalid()
		context["selected_names"] = list(selected)
	return context


def _is_text(candidate: Any) -> bool:
	return isinstance(candidate, str) and 0 < len(candidate) <= MAX_NAME_LENGTH


def _invalid() -> ToolDenied:
	return ToolDenied(
		"invalid_arguments",
		_(
			"The page context is invalid. Send doctype, and optionally name and up to {0} selected_names.",
			context=CONTEXT,
		).format(MAX_SELECTED),
	)
