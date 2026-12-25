# SPDX-License-Identifier: MIT
"""A record links only to an existing record of the type that its field schema names (CC-02).

`doc_events["*"]["validate"]` runs `check_links` on every save, after the client values are
set. The target type comes from the server meta, never from the request:
- a "Link" field names its type in `options`,
- a "Dynamic Link" field names, in `options`, the field of the same record that holds the type.

Each site has its own database, so the check only sees the records of the current site.

The hook keeps Frappe's usual opt outs: `doc.flags.ignore_links`, and app install, migrate,
patch and data import, which load trusted or ordered data.

CC-81: the session user must also be able to read the target record. A record that the user may
not read gets the same answer as a missing record, so the answer shows neither its existence nor
its name. The check skips a value that the saved record already had, and a server save with
`doc.flags.ignore_permissions`. A link to a DocType names a schema, not a record, so it is exempt.
"""

LINK_TYPES = ("Link", "Dynamic Link")
SCHEMA_TARGETS = frozenset({"DocType"})


def check_links(doc, method=None):
	"""doc_events["*"]["validate"]: reject a link to a record that is not in the target type."""
	import frappe

	flags = frappe.flags
	if getattr(doc.flags, "ignore_links", False) or any(
		getattr(flags, name, False) for name in ("in_install", "in_migrate", "in_patch", "in_import")
	):
		return
	check_read = not getattr(doc.flags, "ignore_permissions", False)
	previous = _previous_rows(doc) if check_read else {}
	for row in (doc, *doc.get_all_children()):
		meta = frappe.get_meta(row.doctype)
		for field in meta.fields:
			if field.fieldtype in LINK_TYPES and row.get(field.fieldname):
				_check(frappe, row, field, check_read and not _unchanged(previous, row, field))


def _previous_rows(doc):
	before = getattr(doc, "get_doc_before_save", lambda: None)()
	if not before:
		return {}
	return {(row.doctype, row.name): row for row in (before, *before.get_all_children()) if row.name}


def _unchanged(previous, row, field):
	# The user already saw a value that the saved record had. Keeping it reveals nothing new.
	old = previous.get((row.doctype, getattr(row, "name", None)))
	if old is None or old.get(field.fieldname) != row.get(field.fieldname):
		return False
	return field.fieldtype == "Link" or old.get(field.options) == row.get(field.options)


def _check(frappe, row, field, check_read):
	linked_name = row.get(field.fieldname)
	target = field.options if field.fieldtype == "Link" else row.get(field.options)
	if (
		isinstance(linked_name, str)
		and isinstance(target, str)
		and target
		and frappe.db.exists("DocType", target)
		and _exists(frappe, target, linked_name)
		and (not check_read or target in SCHEMA_TARGETS or _readable(frappe, target, linked_name))
	):
		return
	# The message leaves out the linked name. A forbidden and a missing record read the same.
	frappe.throw(
		frappe._("{0}: the linked record could not be found in {1}.").format(field.fieldname, target or "-"),
		frappe.LinkValidationError,
	)


def _readable(frappe, target, linked_name):
	# Frappe may add a denial message to the response. The message would show that the record exists.
	previous = frappe.flags.mute_messages
	frappe.flags.mute_messages = True
	try:
		return bool(frappe.has_permission(target, "read", doc=linked_name, user=frappe.session.user))
	finally:
		frappe.flags.mute_messages = previous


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
