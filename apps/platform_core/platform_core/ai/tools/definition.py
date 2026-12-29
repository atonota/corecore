"""Definition tools: describe the DocType, its fields and the user's permissions."""

import frappe
from frappe import _
from frappe.mcp.tools import ToolArguments
from frappe.model import NO_VALUE_FIELDS
from pydantic import Field

from platform_core.ai import fields, policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.tools import envelope

LAYOUT_FIELDTYPES = NO_VALUE_FIELDS - {"Table", "Table MultiSelect"}
# Named here so that a test can lower it for this module.
MAX_RESULT_BYTES = envelope.MAX_RESULT_BYTES
PERMISSION_TYPES = ("read", "write", "create", "delete", "submit", "cancel")


class SearchDoctypesArguments(ToolArguments):
	query: str | None = Field(default=None, min_length=1)
	limit: int = Field(default=50, ge=1, le=100)


class GetDoctypeSchemaArguments(ToolArguments):
	doctype: str = Field(min_length=1, max_length=140)


def search_doctypes(query: str | None = None, limit: int = 50) -> dict:
	"""Returns the DocType names the user can read."""
	needle = (query or "").lower()
	names = sorted(
		name
		for name in frappe.get_user().get_can_read()
		if name not in policy.READ_BLOCKED and needle in name.lower()
	)
	return envelope.stamp({"doctypes": names[:limit]}, "DocType list")


def get_doctype_schema(doctype: str) -> dict:
	"""Builds the field definitions from the DocType definition at run time.

	`frappe.get_meta` also includes "Custom Field" and "Property Setter" changes.
	"""
	meta = fields.get_meta(doctype)
	permissions = {
		# The value is returned for information, not for the permission decision.
		ptype: False if meta.istable else bool(frappe.has_permission(doctype, ptype))
		for ptype in PERMISSION_TYPES
	}
	if doctype in policy.READ_BLOCKED:
		raise ToolDenied(
			"blocked_doctype", _("DocType {0} is closed to AI tools.", context=CONTEXT).format(doctype)
		)
	if not meta.istable and not any(permissions.values()):
		raise ToolDenied(
			"permission", _("You have no permission on DocType {0}.", context=CONTEXT).format(doctype)
		)

	# The shell metadata is the one source of the fields a role may see (CC-P718).
	from platform_core.shell.api import user_shown_fieldnames

	user = frappe.session.user
	shown: set[str] = set()
	can_read: set[str] = set()
	can_write: set[str] = set()
	for parenttype in _parents_shown_to(doctype, user) if meta.istable else (None,):
		parent_shown = user_shown_fieldnames(meta, user, parenttype=parenttype)
		shown |= parent_shown
		can_read |= fields.readable(meta, parenttype) & parent_shown
		can_write |= fields.writable(meta, parenttype) & parent_shown
	write_closed = doctype in policy.WRITE_BLOCKED or doctype in policy.ADMIN_DOCTYPES
	return envelope.stamp(
		_schema(doctype, meta, permissions, can_read, can_write, write_closed, shown),
		f"DocType definition: {doctype}",
	)


def _parents_shown_to(child_doctype: str, user: str) -> list[str]:
	"""The DocTypes that show the user a table of `child_doctype`.

	A child table takes its field permissions from its parent. A parent closed to the user, or one
	that hides the table from the user's role, does not open the rows.
	"""
	from platform_core.shell.api import user_shown_fieldnames

	table_field = {"fieldtype": ["in", ["Table", "Table MultiSelect"]], "options": child_doctype}
	candidates = set(frappe.get_all("DocField", filters=table_field, pluck="parent"))
	candidates.update(frappe.get_all("Custom Field", filters=table_field, pluck="dt"))
	parents = []
	for parenttype in sorted(candidates - set(policy.READ_BLOCKED)):
		if not frappe.has_permission(parenttype, "read"):
			continue
		parent_meta = fields.get_meta(parenttype)
		shown = user_shown_fieldnames(parent_meta, user)
		if any(
			field.options == child_doctype and field.fieldname in shown
			for field in parent_meta.get_table_fields()
		):
			parents.append(parenttype)
	return parents


def _schema(
	doctype: str,
	meta,
	permissions: dict,
	can_read: set,
	can_write: set,
	write_closed: bool,
	shown: set[str],
) -> dict:
	"""A field hidden from the user's role is left out of the definition, not only marked."""
	# The byte limit covers the whole definition: the head with the description, then the fields.
	head = {
		"doctype": doctype,
		"description": meta.description,
		"module": meta.module,
		"is_submittable": bool(meta.is_submittable),
		"is_single": bool(meta.issingle),
		"is_child_table": bool(meta.istable),
		"title_field": meta.title_field if meta.title_field in shown else None,
		"generic_write_tools": "closed" if write_closed else "open",
		"permissions": permissions,
		"fields": [],
		"truncated": False,
	}
	cut = False
	over = envelope.size(head) - MAX_RESULT_BYTES
	if over > 0:
		# The description alone is over the limit. It is shortened, so the caller still gets its start.
		text = head["description"] or ""
		head["description"], cut = text[: max(0, len(text) - over)], True
	service = fields.field_policy_service()
	described = [
		_field_schema(service, doctype, field, can_read, can_write, write_closed)
		for field in meta.fields
		if field.fieldtype not in LAYOUT_FIELDTYPES and field.fieldname in shown
	]
	fields_list, fields_cut = envelope.fit_rows(described, MAX_RESULT_BYTES - envelope.size(head) + 2)
	return {**head, "fields": fields_list, "truncated": cut or fields_cut}


def _field_schema(
	service: fields.FieldPolicyService,
	doctype: str,
	field,
	can_read: set[str],
	can_write: set[str],
	write_closed: bool,
) -> dict:
	secret = policy.is_secret_field(field)
	assigned = service.assign(
		doctype,
		field,
		can_read_field=field.fieldname in can_read,
		can_write_field=field.fieldname in can_write,
		write_open=not write_closed,
	)
	result = {
		"fieldname": field.fieldname,
		"fieldtype": field.fieldtype,
		"category": assigned.category,
		"capabilities": list(assigned.capabilities),
		"outbound_allowed": assigned.outbound_allowed,
		"label": field.label,
		"description": field.description,
		"options": field.options,
		"reqd": bool(field.reqd),
		"read_only": bool(field.read_only),
		"permlevel": field.permlevel or 0,
		"secret": secret,
		"readable": field.fieldname in can_read,
		"writable": field.fieldname in can_write and not field.read_only,
	}
	if field.fieldtype == "Date" and "propose" in assigned.capabilities:
		date_format = fields.DateProposal(frappe.get_system_settings).date_format
		result["description"] = f"{field.description or ''} Date format: {date_format}.".strip()
	return {key: value for key, value in result.items() if value is not None}
