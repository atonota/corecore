"""G-97: field labels and hidden flags of the panel's customization page (AJA-2516, AJA-2533).

A “Property Setter” record changes one property of a field. The same type also sets the permission
level of a field. hrms_tr keeps `Employee.date_of_birth` at level 1 (`04_property_setter.json`).
Level 0 would open personal data to every employee of the tenant. So no role but the trusted
callers writes the type in general (`guard_property_setter`). The three functions below change only
the `label` and `hidden` properties of a field and write every other value of the record themselves.

A system field does not change. The caller gets 403. Hiding a field is not a security setting:
the server still reads a hidden field.

ERPNext and HRMS write field settings themselves when a settings record is saved (AJA-2961), for
example “HR Settings”. The guard lets those writes pass for the six properties of
`SERVER_PROPERTIES`. The list was read from ERPNext 16.55.0 and HRMS 16.54.1 on Frappe 16.56.0.
Check the list and `SERVER_EXPRESSIONS` again when the version of ERPNext or HRMS changes: search
both applications for `make_property_setter`. `permlevel` never joins the list.
"""

import json
import os
from pathlib import Path

import frappe
from frappe import _
from frappe.model import child_table_fields, default_fields
from frappe.utils import cint
from frappe.utils.caching import request_cache

from platform_core.access import tenant_admin

# The only properties the endpoints change, with the Frappe type of their value.
PROPERTIES = {"label": "Data", "hidden": "Check"}
# Frappe's own columns. They are not fields of the type's form.
SYSTEM_COLUMNS = frozenset({*default_fields, *child_table_fields, "amended_from", "naming_series"})
LABEL_LENGTH = 140
# The field properties server code writes for a user who is no System Manager (AJA-2961). None of
# them changes who reads a field. `permlevel`, `ignore_user_permissions`, `fetch_from`,
# `depends_on` and `options` stay out.
SERVER_PROPERTIES = frozenset(
	{"hidden", "print_hide", "reqd", "read_only", "precision", "mandatory_depends_on"}
)
# `mandatory_depends_on` holds code. Only the two values ERPNext writes pass
# (`selling_settings.py`, `toggle_discount_accounting_fields`).
SERVER_EXPRESSIONS = frozenset({"", "eval: doc.discount_amount"})


def _server_write(doc) -> bool:
	"""A harmless field setting that server code writes or deletes (AJA-2961).

	All four conditions hold: the record skips the permission check, which only server code can
	ask for; it is a setting of a field; its property is one of `SERVER_PROPERTIES`; and no
	fixture file of an application installs the same record. Frappe deletes the old record before
	it writes the new one, with the same flag, so a delete meets the same conditions.
	"""
	flags = doc.flags if isinstance(doc.flags, dict) else {}
	if not flags.get("ignore_permissions"):
		return False
	if doc.doctype_or_field != "DocField" or doc.property not in SERVER_PROPERTIES:
		return False
	if doc.property == "mandatory_depends_on":
		expression = "" if doc.value is None else doc.value
		if not isinstance(expression, str) or expression not in SERVER_EXPRESSIONS:
			return False
	return (doc.doc_type, doc.field_name, doc.property) not in fixture_keys()


def guard_property_setter(doc, method=None, *args, **kwargs) -> None:
	"""Closes every path but the endpoints below: the REST API, data import and AI writes too.

	One delete passes: Frappe deletes the settings of a field when the field is deleted
	(`CustomField.on_trash`). `tenant_admin.GuardedCustomField` checks that delete first and names
	the field in a flag. A delete of the same record on any other path is refused.

	Server code also writes six harmless properties of a field (`_server_write`). The level of a
	field is not one of them: no path but a trusted caller writes or deletes a `permlevel` record.
	"""
	if tenant_admin._trusted() or frappe.flags.platform_customization_write:
		return
	if method == "on_trash" and frappe.flags.platform_field_delete == (doc.doc_type, doc.field_name):
		return
	if _server_write(doc):
		return
	tenant_admin._deny(_("Only a System Manager can change field properties."))


@request_cache
def fixture_keys() -> frozenset[tuple[str, str, str]]:
	"""(type, field, property) of every “Property Setter” in the fixture files of the installed apps.

	The files are read once in a request. A file or a folder that cannot be read stops the request:
	a skipped file would drop its protected records from the list. Only an application without a
	fixture folder is skipped.
	"""
	keys = set()
	for app in frappe.get_installed_apps():
		folder = Path(frappe.get_app_path(app, "fixtures"))
		# `Path.glob` and `Path.is_dir` hide the error of a folder they cannot read.
		try:
			names = os.listdir(folder)
		except FileNotFoundError:
			continue
		for path in sorted(folder / name for name in names if name.endswith(".json")):
			rows = json.loads(path.read_text(encoding="utf-8"))
			# Frappe installs a file that holds one record too (`import_file_by_path`).
			if isinstance(rows, dict):
				rows = [rows]
			if not isinstance(rows, list):
				raise ValueError(f"Fixture file {path} holds neither a record nor a list.")
			for row in rows:
				if isinstance(row, dict) and row.get("doctype") == "Property Setter":
					keys.add((row.get("doc_type"), row.get("field_name"), row.get("property")))
	return frozenset(keys)


def _require_type(doctype: str) -> None:
	if not doctype or not frappe.db.exists("DocType", doctype):
		frappe.throw(_("Document type {0} not found.").format(doctype), frappe.DoesNotExistError)
	if not tenant_admin._trusted() and not tenant_admin.grantable_type(doctype):
		tenant_admin._deny(_("Only a System Manager can customize {0}.").format(doctype))


def _require_property(prop: str) -> None:
	if prop not in PROPERTIES:
		tenant_admin._deny(_("Only the label and the hidden flag of a field can change here."))


def _application_field(doctype: str, fieldname: str) -> bool:
	# The flag of the type's own custom field is system data (exception to G-3).
	return bool(
		frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": fieldname}, "is_system_generated")
	)


def _system_field(doctype: str, df) -> bool:
	"""A field no property of which changes: a column of Frappe, a required field or a field an
	application added. The list and the write endpoints share this answer."""
	return (
		df.fieldname in SYSTEM_COLUMNS
		or bool(df.reqd)
		or (bool(df.get("is_custom_field")) and _application_field(doctype, df.fieldname))
	)


def _guarded_field(df) -> bool:
	"""A field whose hidden flag guards the server: above level 0, or it ignores user permissions.

	Frappe's link search skips user permissions only for a shown field
	(`frappe.desk.search.validate_ignore_user_permissions`), so showing it would widen access.
	"""
	return cint(df.permlevel) > 0 or bool(cint(df.get("ignore_user_permissions")))


def _hidden_locked(doctype: str, df) -> bool:
	"""A guarded field keeps its hidden flag. Its label may change."""
	return _system_field(doctype, df) or _guarded_field(df)


def _require_open_field(doctype: str, fieldname: str, prop: str):
	"""The field's definition, or 403 for a system field and for a record an application wrote."""
	if fieldname in SYSTEM_COLUMNS:
		tenant_admin._deny(_("The field {0} is a system field.").format(fieldname))
	df = frappe.get_meta(doctype).get_field(fieldname)
	if df is None:
		frappe.throw(_("Field {0} not found in {1}.").format(fieldname, doctype), frappe.DoesNotExistError)
	locked = _hidden_locked(doctype, df) if prop == "hidden" else _system_field(doctype, df)
	if locked or (doctype, fieldname, prop) in fixture_keys():
		tenant_admin._deny(_("The field {0} is a system field.").format(fieldname))
	return df


def _value(prop: str, requested_value) -> str:
	if prop == "label":
		label = requested_value.strip() if isinstance(requested_value, str) else ""
		if not label or len(label) > LABEL_LENGTH:
			frappe.throw(_("The label must have from 1 to {0} characters.").format(LABEL_LENGTH))
		return label
	if isinstance(requested_value, bool) or requested_value in (0, 1, "0", "1"):
		# `1.0` equals 1. The stored text is still "0" or "1".
		return "1" if cint(requested_value) else "0"
	frappe.throw(_("The hidden flag must be 0 or 1."))


def _setter_name(doctype: str, fieldname: str, prop: str) -> str | None:
	# The endpoint reads the one record it changes (exception to G-3).
	return frappe.db.get_value(
		"Property Setter",
		{"doctype_or_field": "DocField", "doc_type": doctype, "field_name": fieldname, "property": prop},
	)


def _write(callback) -> None:
	"""Runs one write of these endpoints past `guard_property_setter`."""
	frappe.flags.platform_customization_write = True
	try:
		callback()
	finally:
		frappe.flags.platform_customization_write = False


def list_field_properties(doctype: str) -> dict:
	"""The label and hidden records of a type, and which fields stay as they are."""
	tenant_admin.require_manager()
	_require_type(doctype)
	locked = fixture_keys()
	# Only the two properties are read. A `permlevel` record is never returned (exception to G-3).
	# list-limit: two properties of one DocType's fields. A DocType has a fixed field count.
	rows = frappe.get_all(
		"Property Setter",
		filters={"doc_type": doctype, "doctype_or_field": "DocField", "property": ("in", list(PROPERTIES))},
		fields=["field_name", "property", "value"],
		order_by="field_name asc, property asc",
		limit=0,
	)
	properties = [
		{
			"fieldname": row.field_name,
			"property": row.property,
			"value": row.value,
			"locked": (doctype, row.field_name, row.property) in locked,
		}
		for row in rows
	]
	fields = []
	for df in frappe.get_meta(doctype).fields:
		if not df.fieldname:
			continue
		# One answer serves both flags: `_system_field` may read the database.
		system = _system_field(doctype, df)
		fields.append(
			{
				"fieldname": df.fieldname,
				"label": df.label,
				"fieldtype": df.fieldtype,
				"system": system,
				"hidden_locked": system or _guarded_field(df),
			}
		)
	return {"doctype": doctype, "properties": properties, "fields": fields}


def set_field_property(doctype: str, fieldname: str, prop: str, property_value) -> dict:
	"""Adds or changes the label or the hidden flag of a field."""
	tenant_admin.require_manager()
	_require_property(prop)
	_require_type(doctype)
	_require_open_field(doctype, fieldname, prop)
	stored = _value(prop, property_value)
	doc = frappe.get_doc(
		{
			"doctype": "Property Setter",
			"doctype_or_field": "DocField",
			"doc_type": doctype,
			"field_name": fieldname,
			"property": prop,
			"value": stored,
			"property_type": PROPERTIES[prop],
			"is_system_generated": 0,
		}
	)
	doc.flags.validate_fields_for_doctype = True
	# ignore-permissions: require_manager and the type, field and property checks above decide the right. `PropertySetter.validate` deletes the old record.
	_write(lambda: doc.insert(ignore_permissions=True))
	frappe.clear_cache(doctype=doctype)
	return {"doctype": doctype, "fieldname": fieldname, "property": prop, "value": stored}


def remove_field_property(doctype: str, fieldname: str, prop: str) -> dict:
	"""Deletes the label or hidden record of a field. The field shows its standard value again.

	A field that became required can still be reset unless its visibility protects permissions.
	"""
	tenant_admin.require_manager()
	_require_property(prop)
	_require_type(doctype)
	if (doctype, fieldname, prop) in fixture_keys():
		tenant_admin._deny(_("The field {0} is a system field.").format(fieldname))
	if prop == "hidden":
		df = frappe.get_meta(doctype).get_field(fieldname)
		if df is not None and _guarded_field(df):
			tenant_admin._deny(_("The field {0} is a system field.").format(fieldname))
	name = _setter_name(doctype, fieldname, prop)
	if not name:
		frappe.throw(_("The field has no such setting."), frappe.DoesNotExistError)
	# ignore-permissions: require_manager and the type, property and fixture checks above decide the right.
	_write(lambda: frappe.delete_doc("Property Setter", name, ignore_permissions=True, force=True))
	frappe.clear_cache(doctype=doctype)
	return {"doctype": doctype, "fieldname": fieldname, "property": prop}
