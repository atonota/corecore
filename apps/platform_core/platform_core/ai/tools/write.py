"""Write tools. Each tool has a preview function and an execute function.

The model only triggers the preview. The execute function is called only after human approval,
from inside `proposals.approve` (G-86). Execution checks the permission again.
"""

from typing import Any

import frappe
from frappe import _
from frappe.mcp.tools import ToolArguments
from pydantic import Field

from platform_core.ai import fields, policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.privacy import masking

ROW_RESERVED_KEYS = frozenset({"parenttype", "parentfield"})
RESERVED_KEYS = frozenset(
	{"doctype", "docstatus", "owner", "creation", "modified", "modified_by", "idx", "parent"}
)


SOURCES_DESCRIPTION = (
	"Optional. The records the proposal is based on (CC-118). Each item names the proposed field, "
	"and the record by doctype and name, as the read tools returned it. It may add the label it saw. "
	"The server checks each record and shows its own label and link. A source that cannot be "
	"verified refuses the proposal. Do not send links. An item may add a short plain reason of at "
	"most 200 characters on one line. Send no other reasoning."
)


class CreateDocumentArguments(ToolArguments):
	doctype: str = Field(min_length=1, max_length=140)
	data: dict[str, Any]
	sources: list[dict[str, Any]] | None = Field(default=None, description=SOURCES_DESCRIPTION)


class UpdateDocumentArguments(ToolArguments):
	doctype: str = Field(min_length=1, max_length=140)
	name: str = Field(min_length=1, max_length=140)
	data: dict[str, Any]
	sources: list[dict[str, Any]] | None = Field(default=None, description=SOURCES_DESCRIPTION)


class DocumentTargetArguments(ToolArguments):
	doctype: str = Field(min_length=1, max_length=140)
	name: str = Field(min_length=1, max_length=140)


def writable_meta(doctype: str):
	"""Returns the definition if the DocType is open to the general write tools."""
	# The name lists are checked before the definition is loaded. A closed DocType answers the
	# same way whether or not it is installed on this site.
	if doctype in policy.WRITE_BLOCKED:
		raise ToolDenied(
			"blocked_doctype", _("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype)
		)
	if doctype in policy.ADMIN_DOCTYPES:
		raise ToolDenied(
			"admin_only", _("DocType {0} changes only through admin tools.", context=CONTEXT).format(doctype)
		)
	if policy.is_closed_by_app(doctype):
		raise ToolDenied(
			"blocked_doctype", _("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype)
		)
	meta = fields.get_meta(doctype)
	if policy.is_framework_doctype(meta):
		raise ToolDenied(
			"blocked_doctype",
			_("Framework DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype),
		)
	if meta.istable:
		raise ToolDenied(
			"invalid_arguments", _("Change child rows through their parent document.", context=CONTEXT)
		)
	return meta


def check_data(meta, data: dict[str, Any], *, doc=None, allow_name: bool = False) -> None:
	"""Validates the fields to write against the definition and the user's permission.

	`doc` is the record being updated. It is `None` for a new record. Child rows are checked against it.
	"""
	if not data:
		raise ToolDenied("invalid_arguments", _("data must name at least one field.", context=CONTEXT))
	can_write = fields.writable(meta)
	option_service = fields.select_option_service()
	for key, value in data.items():
		if key == "name" and allow_name and meta.autoname == "prompt":
			continue
		field = meta.get_field(key)
		if key in RESERVED_KEYS or key == "name" or field is None:
			raise ToolDenied("invalid_arguments", _("Field {0} cannot be set.", context=CONTEXT).format(key))
		if policy.is_secret_field(field):
			raise ToolDenied(
				"secret_field", _("Field {0} is secret. A human enters it.", context=CONTEXT).format(key)
			)
		if key not in can_write:
			raise ToolDenied(
				"field_not_permitted", _("You may not write field {0}.", context=CONTEXT).format(key)
			)
		fields.check_not_masked(field, value)
		option_service.check_write_option(meta.name, field, value)
		if field.fieldtype == "Date" and value not in (None, ""):
			data[key] = fields.DateProposal(frappe.get_system_settings).normalize(value)
		if field.fieldtype in ("Table", "Table MultiSelect"):
			_check_rows(meta, field, value, doc)


def _check_rows(meta, field, rows: Any, doc) -> None:
	"""Checks the child table rows.

	Frappe updates a row by its name only and writes the parent record to the row itself
	(`_init_child` and `update_child_table` in `frappe/model/document.py`). Therefore:

	- A row name can only be the name of a row in this table of this parent record.
	- For a new record and a new row the name is not taken from the client.
	- Row fields also need field-level write permission. Frappe skips this for a new record.
	"""
	if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
		raise ToolDenied(
			"invalid_arguments", _("Field {0} takes a list of rows.", context=CONTEXT).format(field.fieldname)
		)
	child_meta = frappe.get_meta(field.options)
	can_write = fields.writable(child_meta, parenttype=meta.name)
	option_service = fields.select_option_service()
	own_rows = {row.name for row in (doc.get(field.fieldname) or [])} if doc is not None else set()
	seen = set()
	for row in rows:
		for key in row:
			if key == "name":
				name = row[key]
				if not isinstance(name, str) or name not in own_rows or name in seen:
					raise ToolDenied(
						"invalid_arguments",
						_(
							"A row name must be an existing row of this document. New rows carry no name.",
							context=CONTEXT,
						),
					)
				seen.add(name)
				continue
			child_field = child_meta.get_field(key)
			if child_field is None or key in RESERVED_KEYS or key in ROW_RESERVED_KEYS:
				raise ToolDenied(
					"invalid_arguments", _("Row field {0} cannot be set.", context=CONTEXT).format(key)
				)
			if policy.is_secret_field(child_field):
				raise ToolDenied(
					"secret_field", _("Field {0} is secret. A human enters it.", context=CONTEXT).format(key)
				)
			if key not in can_write:
				raise ToolDenied(
					"field_not_permitted", _("You may not write row field {0}.", context=CONTEXT).format(key)
				)
			if "name" not in row:
				# A new row has no stored value to keep. The marker would be written as data.
				fields.check_not_masked(child_field, row[key])
			option_service.check_write_option(child_meta.name, child_field, row[key])
			if child_field.fieldtype == "Date" and row[key] not in (None, ""):
				row[key] = fields.DateProposal(frappe.get_system_settings).normalize(row[key])
			if child_field.fieldtype in ("Table", "Table MultiSelect"):
				raise ToolDenied(
					"invalid_arguments", _("Rows cannot carry their own tables.", context=CONTEXT)
				)


def drafted(meta, submitted: dict[str, Any]) -> dict[str, Any]:
	"""The values to write, with each number at the field's exact scale (CC-112).

	A value with more decimals than the field keeps is refused here. Saving it would round it.
	Child rows are drafted against their own definition.
	"""
	drafted_values = fields.number_drafts(meta, submitted)
	for key, rows in drafted_values.items():
		field = meta.get_field(key)
		if field is not None and field.fieldtype in ("Table", "Table MultiSelect") and isinstance(rows, list):
			child_meta = frappe.get_meta(field.options)
			drafted_values[key] = [
				fields.number_drafts(child_meta, row) if isinstance(row, dict) else row for row in rows
			]
	return drafted_values


def with_sources(changes: list[dict], sources: Any) -> list[dict]:
	"""Add the verified sources of each proposed field to its change (CC-118).

	The sources are only shown to the human. They are never written to the record.
	"""
	verified = fields.suggestion_source_verifier().verify(
		{change["fieldname"] for change in changes}, sources
	)
	return [
		{**change, "sources": verified[change["fieldname"]]} if change["fieldname"] in verified else change
		for change in changes
	]


def _select_option_details(meta, changes_map: dict[str, Any]) -> dict[str, Any] | None:
	option_service = fields.select_option_service()
	resolved_options: dict[str, dict[str, str]] = {}
	for key, submitted in changes_map.items():
		target_field = meta.get_field(key)
		if target_field is None:
			continue
		matched = option_service.check_write_option(meta.name, target_field, submitted)
		if matched is not None:
			resolved_options[key] = {"code": matched.code, "label": matched.label}
	return {"options": resolved_options} if resolved_options else None


def _spec(
	action: str,
	summary: str,
	doctype: str,
	doc=None,
	changes: list | None = None,
	details: dict[str, Any] | None = None,
) -> dict:
	spec = {
		"action": action,
		"summary": summary,
		"changes": changes or [],
		"target_doctype": doctype,
		"target_name": doc.name if doc is not None else None,
		"target_version": str(doc.modified) if doc is not None else None,
	}
	if details is not None:
		spec["details"] = details
	return spec


def _load(doctype: str, name: str, ptype: str, expected_version: str | None = None):
	"""Loads the record and checks the permission.

	Execution passes `expected_version`. The record is then read with a row lock and compared
	with the version in the preview. This way a change made in between is not overwritten.
	"""
	meta = writable_meta(doctype)
	doc = frappe.get_doc(doctype, name, for_update=expected_version is not None)
	doc.check_permission(ptype)
	if expected_version is not None and str(doc.modified) != expected_version:
		raise ToolDenied("document_changed", _("The document changed after the preview.", context=CONTEXT))
	return meta, doc


# --- create ---


def preview_create(doctype: str, data: dict[str, Any], sources: list | None = None) -> dict:
	meta = writable_meta(doctype)
	if not frappe.has_permission(doctype, "create"):
		raise ToolDenied("permission", _("You may not create {0}.", context=CONTEXT).format(doctype))
	check_data(meta, data, allow_name=True)
	changes = [
		{
			"fieldname": key,
			"label": getattr(meta.get_field(key), "label", None),
			"old": None,
			"new": shown_value(meta, key, value),
		}
		for key, value in drafted(meta, data).items()
	]
	return _spec(
		"create",
		f"Create a new {doctype}",
		doctype,
		changes=with_sources(changes, sources),
		details=_select_option_details(meta, data),
	)


def prepare_create(doctype: str, data: dict[str, Any], sources: list | None = None) -> tuple:
	"""Pre-check for a create. Calls no Frappe document method. Sources are never written."""
	meta = writable_meta(doctype)
	if not frappe.has_permission(doctype, "create"):
		raise ToolDenied("permission", _("You may not create {0}.", context=CONTEXT).format(doctype))
	check_data(meta, data, allow_name=True)
	return doctype, drafted(meta, data)


def write_create(prepared: tuple) -> dict:
	doctype, data = prepared
	doc = frappe.new_doc(doctype)
	doc.update(data)
	doc.insert()
	return {"name": doc.name}


# --- update ---


def restore_masked(meta, doc, submitted: dict[str, Any]) -> dict[str, Any]:
	"""Keep the stored personal values of the existing rows that the client sends back (G-90).

	The client read those values only as the mask marker. The submitted list replaces the whole
	table, so a row that carries the marker or leaves the field out would erase the value.
	The caller's dict is not changed.
	"""
	restored = dict(submitted)
	for key, rows in submitted.items():
		field = meta.get_field(key)
		if (
			field is None
			or field.fieldtype not in ("Table", "Table MultiSelect")
			or not isinstance(rows, list)
		):
			continue
		child_meta = frappe.get_meta(field.options)
		personal = [child.fieldname for child in child_meta.fields if fields.is_personal(child)]
		stored = {row.name: row for row in (doc.get(key) or [])}
		kept_rows = []
		for row in rows:
			if personal and isinstance(row, dict) and row.get("name") in stored:
				row = dict(row)
				for fieldname in personal:
					if row.get(fieldname, masking.REDACTED) == masking.REDACTED:
						row[fieldname] = stored[row["name"]].get(fieldname)
			kept_rows.append(row)
		restored[key] = kept_rows
	return restored


def shown_value(meta, key: str, submitted: Any) -> Any:
	"""The new value as the preview shows it. The preview goes back to the client and the model (G-90)."""
	field = meta.get_field(key)
	if field is None:
		# A prompted name on create has no field. It is not personal data by class.
		return submitted
	if field.fieldtype in ("Table", "Table MultiSelect") and isinstance(submitted, list):
		child_meta = frappe.get_meta(field.options)
		return [fields.mask_row(row, child_meta) if isinstance(row, dict) else row for row in submitted]
	return masking.mask_value(submitted) if fields.is_personal(field) else submitted


def preview_update(doctype: str, name: str, data: dict[str, Any], sources: list | None = None) -> dict:
	meta, doc = _load(doctype, name, "write")
	check_data(meta, data, doc=doc)
	kept = drafted(meta, restore_masked(meta, doc, data))
	can_read = fields.readable(meta)
	changes = [
		{
			"fieldname": key,
			"label": meta.get_field(key).label,
			"old": _old_value(meta, doc, key) if key in can_read else None,
			"new": shown_value(meta, key, value),
		}
		for key, value in kept.items()
	]
	return _spec(
		"update",
		f"Update {doctype} {name}",
		doctype,
		doc,
		with_sources(changes, sources),
		details=_select_option_details(meta, kept),
	)


def _old_value(meta, doc, key: str) -> Any:
	"""The old value in the preview. For a child table the readable fields of the rows are shown.

	The submitted row list replaces the whole table. The human must also see the row to be deleted.
	"""
	value = doc.get(key)
	if not isinstance(value, list):
		# The preview goes back to the client. A personal field shows only the mask (G-90).
		return masking.mask_value(value) if fields.is_personal(meta.get_field(key)) else value
	child_meta = frappe.get_meta(meta.get_field(key).options)
	return [fields.clean(row.as_dict(), child_meta, meta.name) for row in value]


def prepare_update(
	doctype: str,
	name: str,
	data: dict[str, Any],
	expected_version: str | None = None,
	sources: list | None = None,
) -> tuple:
	"""Pre-check for an update: lock the row, re-check permission, version and every field.

	The sources were checked again by the approval preview. They are never written.
	"""
	meta, doc = _load(doctype, name, "write", expected_version)
	check_data(meta, data, doc=doc)
	return doc, drafted(meta, restore_masked(meta, doc, data))


def write_update(prepared: tuple) -> dict:
	doc, data = prepared
	doc.update(data)
	doc.save()
	return {"name": doc.name}


# --- submit, cancel, delete ---


def _check_submit(meta, doc) -> None:
	if not meta.is_submittable or doc.docstatus != 0:
		raise ToolDenied(
			"invalid_arguments", _("Only a draft of a submittable DocType can be submitted.", context=CONTEXT)
		)


def _check_cancel(doc) -> None:
	if doc.docstatus != 1:
		raise ToolDenied(
			"invalid_arguments", _("Only a submitted document can be cancelled.", context=CONTEXT)
		)


def _check_delete(doc) -> None:
	if doc.docstatus == 1:
		raise ToolDenied(
			"invalid_arguments", _("Cancel a submitted document before deleting it.", context=CONTEXT)
		)


def preview_submit(doctype: str, name: str) -> dict:
	meta, doc = _load(doctype, name, "submit")
	_check_submit(meta, doc)
	return _spec("submit", f"Submit {doctype} {name}", doctype, doc)


def prepare_submit(doctype: str, name: str, expected_version: str | None = None):
	meta, doc = _load(doctype, name, "submit", expected_version)
	_check_submit(meta, doc)
	return doc


def write_submit(doc) -> dict:
	doc.submit()
	return {"name": doc.name}


def preview_cancel(doctype: str, name: str) -> dict:
	_meta, doc = _load(doctype, name, "cancel")
	_check_cancel(doc)
	return _spec("cancel", f"Cancel {doctype} {name}", doctype, doc)


def prepare_cancel(doctype: str, name: str, expected_version: str | None = None):
	_meta, doc = _load(doctype, name, "cancel", expected_version)
	_check_cancel(doc)
	return doc


def write_cancel(doc) -> dict:
	doc.cancel()
	return {"name": doc.name}


def preview_delete(doctype: str, name: str) -> dict:
	_meta, doc = _load(doctype, name, "delete")
	_check_delete(doc)
	return _spec("delete", f"Delete {doctype} {name}", doctype, doc)


def prepare_delete(doctype: str, name: str, expected_version: str | None = None):
	_meta, doc = _load(doctype, name, "delete", expected_version)
	_check_delete(doc)
	return doc


def write_delete(doc) -> dict:
	# `frappe.delete_doc` checks the delete permission and linked documents itself as well.
	frappe.delete_doc(doc.doctype, doc.name)
	return {"name": doc.name}
