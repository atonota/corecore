# SPDX-License-Identifier: MIT
"""Change the order of a child table's rows by their identity (CC-82).

Every saved child row has a permanent `name`. The form sends the new order as a list of these
names, so a row's fields always move with the row. The list must name each current row exactly
once; a missing, unknown or repeated name changes nothing. The parent record must still be at the
version the form read (contracts/idempotency.md, section 7).
"""

import json

import frappe
from frappe.model import get_permitted_fields

from platform_core.shell.record_edit import MAX_NAME_LENGTH, MAX_VERSION_LENGTH, invalid, short_text
from platform_core.version_check import check_version

MAX_ROWS = 500
MAX_ROWS_BYTES = 65_536
TABLE_FIELDTYPE = "Table"


def read_row_names(raw: object) -> list[str]:
	"""The new order arrives as a JSON list of row names, or as its text in a form-encoded request."""
	if isinstance(raw, str):
		if len(raw.encode("utf-8", errors="replace")) > MAX_ROWS_BYTES:
			invalid()
		try:
			raw = json.loads(raw)
		except (ValueError, RecursionError):
			invalid()
	if not isinstance(raw, list) or not raw or len(raw) > MAX_ROWS:
		invalid()
	for row_name in raw:
		if not isinstance(row_name, str) or not row_name or len(row_name) > MAX_NAME_LENGTH:
			invalid()
	if len(set(raw)) != len(raw):
		invalid()
	return raw


def check_table(doctype: str, fieldname: str, user: str) -> None:
	"""Allow only a writable child table field of this DocType."""
	meta = frappe.get_meta(doctype)
	if meta.istable:
		invalid()
	field = meta.get_field(fieldname)
	if not field or field.fieldtype != TABLE_FIELDTYPE or field.read_only:
		invalid()
	writable = set(get_permitted_fields(doctype, user=user, permission_type="write", ignore_virtual=True))
	if fieldname not in writable:
		frappe.throw(
			frappe._("You cannot change one of these fields.", context="shell.record_edit"),
			frappe.PermissionError,
		)


def reorder_rows(user: str) -> dict[str, str]:
	"""Save the new row order of one child table. Return the parent's name and its new version."""
	form = frappe.form_dict
	doctype = short_text(form.get("doctype"), MAX_NAME_LENGTH)
	name = short_text(form.get("name"), MAX_NAME_LENGTH)
	version = short_text(form.get("version"), MAX_VERSION_LENGTH)
	fieldname = short_text(form.get("table"), MAX_NAME_LENGTH)
	order = read_row_names(form.get("rows"))
	check_table(doctype, fieldname, user)
	try:
		doc = frappe.get_doc(doctype, name, for_update=True)
		doc.check_permission("write")
	except frappe.PermissionError:
		# The detailed permission message may identify another organization.
		frappe.clear_messages()
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	check_version(
		doc,
		version,
		frappe._(
			"Another member changed this record after you opened it. Open the latest version and save again.",
			context="shell.record_edit",
		),
	)
	rows = list(doc.get(fieldname) or [])
	by_name = {row.name: row for row in rows if row.name}
	if len(by_name) != len(rows) or set(order) != set(by_name):
		invalid()
	reordered = [by_name[row_name] for row_name in order]
	for index, row in enumerate(reordered, start=1):
		row.idx = index
	doc.set(fieldname, reordered)
	doc.save()
	return {"name": doc.name, "version": str(doc.modified)}
