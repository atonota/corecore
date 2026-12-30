# SPDX-License-Identifier: MIT
"""CC-P399: the record link fields of the Suite Writer document.

Suite 66a0209 has no record link on `Writer Document`
(suite/writer/doctype/writer_document/writer_document.json). These custom fields name the Corecore
record whose read right Corecore Writer endpoints and Frappe document permissions check. They are
added only on a site that has Suite.
"""

from __future__ import annotations

WRITER_DOCTYPE = "Writer Document"
SUITE_APP = "suite"
RECORD_DOCTYPE_FIELD = "custom_reference_doctype"
RECORD_NAME_FIELD = "custom_reference_name"
RECORD_FIELDS = (
	{
		"fieldname": RECORD_DOCTYPE_FIELD,
		"label": "Record Type",
		"fieldtype": "Link",
		"options": "DocType",
		"insert_after": "node",
		"description": (
			"Type of the Corecore record this document belongs to. "
			"Corecore Writer endpoints and Frappe document permissions check its read right."
		),
	},
	{
		"fieldname": RECORD_NAME_FIELD,
		"label": "Record",
		"fieldtype": "Dynamic Link",
		"options": RECORD_DOCTYPE_FIELD,
		"insert_after": RECORD_DOCTYPE_FIELD,
		"description": "Name of the Corecore record this document belongs to.",
	},
)


def has_permission(doc, ptype: str | None = None, user: str | None = None, debug: bool = False) -> bool:
	"""Frappe `has_permission` hook on `Writer Document`: revoked record read right closes the document."""
	import frappe

	checked_user = user or frappe.session.user
	if checked_user == "Administrator":
		return True
	record_doctype = doc.get(RECORD_DOCTYPE_FIELD)
	record_name = doc.get(RECORD_NAME_FIELD)
	if not record_doctype and not record_name:
		return True
	if not record_doctype or not record_name or record_doctype == WRITER_DOCTYPE:
		return False
	try:
		return bool(frappe.has_permission(record_doctype, "read", doc=record_name, user=checked_user))
	except (frappe.DoesNotExistError, ImportError):
		frappe.clear_last_message()
		return False


def ensure_record_fields(app_name: str | None = None) -> None:
	"""Add the fields when Suite is on the site. Running it again changes nothing."""
	import frappe
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	if app_name is not None and app_name != SUITE_APP:
		return
	if not frappe.db.exists("DocType", WRITER_DOCTYPE):
		return
	create_custom_fields({WRITER_DOCTYPE: [dict(field) for field in RECORD_FIELDS]}, update=True)
