"""Versioned edits: a stale version cannot overwrite a newer record (G-125).

The contract is `contracts/idempotency.md`, section 7. The client sends the record's `modified`
value as `version`. The server locks the record and compares the two values. A stale version
changes nothing and gets HTTP 409 with `VersionConflictError`.
"""

from collections.abc import Callable
from typing import Any

import frappe
from frappe import _

from platform_core.audit_history import refuse_audit_history_update


TABLE_FIELDTYPES = frozenset({"Table", "Table MultiSelect"})


class VersionConflictError(frappe.TimestampMismatchError):
	"""The record changed after the client read it."""

	http_status_code = 409


def effective_record_version(doc: Any) -> str:
	"""Return the latest `modified` timestamp across a parent record and its child rows."""
	latest_stamp = str(doc.modified)
	get_children = getattr(doc, "get_all_children", None)
	if callable(get_children):
		child_rows = list(get_children() or ())
	else:
		child_rows = []
		doc_meta = getattr(doc, "meta", None)
		doc_getter = getattr(doc, "get", None)
		for field_def in getattr(doc_meta, "fields", ()):
			if getattr(field_def, "fieldtype", None) in TABLE_FIELDTYPES:
				rows = (
					doc_getter(field_def.fieldname)
					if callable(doc_getter)
					else getattr(doc, field_def.fieldname, None)
				)
				if rows:
					child_rows.extend(rows)
	for child_row in child_rows:
		row_modified = getattr(child_row, "modified", None)
		if row_modified is not None:
			row_stamp = str(row_modified)
			if row_stamp > latest_stamp:
				latest_stamp = row_stamp
	return latest_stamp


def check_version(doc, version: str, message: str | None = None) -> None:
	"""Refuse a stale version. The caller locks and permission-checks the record first.

	The reply carries the latest version, so the client can reload the record and show the conflict.
	"""
	current = effective_record_version(doc)
	if version == current:
		return
	frappe.local.response["conflict"] = {
		"code": VersionConflictError.__name__,
		"doctype": doc.doctype,
		"name": doc.name,
		"current_version": current,
	}
	frappe.throw(
		message or _("This record changed after you opened it.", context="platform_core.version_check"),
		VersionConflictError,
	)


def update_with_version(
	doctype: str,
	name: str,
	version: str,
	values: dict[str, Any],
	message: str | None = None,
	*,
	prepare: Callable[[Any, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, str]:
	"""Change the fields of a record only when the client read its latest version.

	`message` replaces the default conflict text, for example to tell the member what to do next.
	"""
	refuse_audit_history_update(doctype, runtime=frappe)
	doc = frappe.get_doc(doctype, name, for_update=True)
	doc.check_permission("write")
	check_version(doc, version, message)
	final_values = prepare(doc, values) if prepare is not None else values
	doc.update(final_values)
	doc.save()
	return {"name": doc.name, "version": effective_record_version(doc)}
