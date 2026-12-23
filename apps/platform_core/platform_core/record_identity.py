# SPDX-License-Identifier: MIT
"""G-132: a surrogate persistent identity for records whose name is personal data (AJA-109).

The name of a User is an email address, and the name of a Contact or an Employee can hold a
person's name. Links must not carry these names. Each such record gets a random surrogate ID
in a custom field. The value does not depend on the record, so it holds no personal data.
A rename or a save keeps it; a copy gets a new one.
"""

import secrets

import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_field

FIELD = "custom_plt_surrogate_id"
# Employee comes with ERPNext. A site without one of these document types skips it.
DOCTYPES = ("User", "Contact", "Employee")
PREFIX = "rid_"
# Sixteen letters replace the hex digits. An ID then has no digit, so it cannot look like a
# telephone, a national ID or a tax ID number.
LETTERS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
FIELD_DEFINITION = {
	"fieldname": FIELD,
	"label": "Record ID",
	"fieldtype": "Data",
	"length": 36,
	"read_only": 1,
	"no_copy": 1,
	"unique": 1,
	"print_hide": 1,
	"translatable": 0,
	"description": (
		"Random permanent ID of this record. Links use it instead of the record name, "
		"which can hold personal data. The system sets it once and it never changes."
	),
}


def new_id() -> str:
	"""Return a new surrogate ID: 128 random bits from the operating system."""
	return PREFIX + secrets.token_bytes(16).hex().translate(LETTERS)


def ensure() -> None:
	"""Install the field on each document type of this site and fill in the missing values.

	It runs after install, after each migrate and in the patch. A second run changes nothing.
	"""
	for doctype in DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue
		# Only a missing field is created, so a migrate does not rewrite the Custom Field.
		create_custom_field(doctype, FIELD_DEFINITION)
		table = f"tab{doctype}"
		if not frappe.db.get_column_index(table, FIELD, unique=True):
			frappe.db.add_unique(doctype, [FIELD])
		backfill(doctype)


def backfill(doctype: str) -> None:
	"""Give a surrogate ID to each record that has none. Existing values stay.

	The write repeats the empty-value check. A concurrent run may have given the record an ID
	after this run read the names, and links may already use that ID.
	"""
	# list-limit: Backfill every missing record ID in this migration. A partial migration leaves broken links.
	for name in frappe.get_all(doctype, filters={FIELD: ("is", "not set")}, pluck="name"):
		fill(doctype, name)


def fill(doctype: str, name: str) -> None:
	"""Write a new ID to one record only while its value is still empty in the database."""
	table = frappe.qb.DocType(doctype)
	field = table[FIELD]
	(
		frappe.qb.update(table)
		.set(field, new_id())
		.where(table.name == name)
		.where(field.isnull() | (field == ""))
	).run()


def assign(doc, method=None) -> None:
	"""`before_insert`: every new record gets a new ID. A value from the caller or a copy is dropped."""
	if doc.meta.has_field(FIELD):
		doc.set(FIELD, new_id())


def protect(doc, method=None) -> None:
	"""`before_validate`: a saved record keeps its ID. It runs even when validation is skipped."""
	if doc.is_new() or not doc.meta.has_field(FIELD):
		return
	stored = frappe.db.get_value(doc.doctype, doc.name, FIELD)
	if not stored:
		# A record from before the field was installed, which the patch has not reached yet.
		# The patch may give it an ID after the read above. So the ID is written in the
		# database only while the value is empty, and the save then keeps the stored value.
		fill(doc.doctype, doc.name)
		doc.set(FIELD, frappe.db.get_value(doc.doctype, doc.name, FIELD))
		return
	incoming = doc.get(FIELD)
	if incoming and incoming != stored:
		frappe.throw(_("The record ID cannot be changed."), frappe.ValidationError)
	# A client that sends the document without the field does not clear the value.
	doc.set(FIELD, stored)
