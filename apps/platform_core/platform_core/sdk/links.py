# SPDX-License-Identifier: MIT
"""A record links only to an existing record of the type that its field schema names (CC-02).

`doc_events["*"]["validate"]` runs `check_links` on every save, after the client values are
set. The target type comes from the server meta, never from the request:
- a "Link" field names its type in `options`,
- a "Dynamic Link" field names, in `options`, the field of the same record that holds the type.

Each site has its own database, so the check only sees the records of the current site.
The hook keeps Frappe's usual opt outs: `doc.flags.ignore_links`, and app install, migrate,
patch and data import, which load trusted or ordered data.
"""

LINK_TYPES = ("Link", "Dynamic Link")


def check_links(doc, method=None):
	"""doc_events["*"]["validate"]: reject a link to a record that is not in the target type."""
	import frappe

	flags = frappe.flags
	if getattr(doc.flags, "ignore_links", False) or any(
		getattr(flags, name, False) for name in ("in_install", "in_migrate", "in_patch", "in_import")
	):
		return
	for row in (doc, *doc.get_all_children()):
		meta = frappe.get_meta(row.doctype)
		for field in meta.fields:
			if field.fieldtype in LINK_TYPES and row.get(field.fieldname):
				_check(frappe, row, field)


def _check(frappe, row, field):
	linked_name = row.get(field.fieldname)
	target = field.options if field.fieldtype == "Link" else row.get(field.options)
	if (
		isinstance(linked_name, str)
		and isinstance(target, str)
		and target
		and frappe.db.exists("DocType", target)
		and _exists(frappe, target, linked_name)
	):
		return
	frappe.throw(
		frappe._("{0}: {1} could not be found in {2}.").format(field.fieldname, linked_name, target or "-"),
		frappe.LinkValidationError,
	)


def _exists(frappe, target, linked_name):
	meta = frappe.get_meta(target)
	# A virtual DocType has no table. Its controller answers for its own records.
	if getattr(meta, "is_virtual", False):
		try:
			linked = frappe.get_doc(target, linked_name)
		except frappe.DoesNotExistError:
			return False
		return linked.name == linked_name and linked.doctype == target
	# A single DocType has one record, named after the DocType itself.
	if meta.issingle:
		return linked_name == target
	return bool(frappe.db.exists(target, linked_name))
