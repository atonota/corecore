# SPDX-License-Identifier: MIT
"""G-153: export, import and the upgrade report of a tenant's own customizations (AJA-7050).

A tenant customizes its site with two records. A “Custom Field” adds a field to a business type.
A “Property Setter” changes the label or the hidden flag of a field (G-97). The guards of
`tenant_admin` and `customization` decide which record a tenant may write. This module only
reads those records and writes them again through the same guards.

A record of the tenant is a field named with the `custom_` prefix that no application installed
(`is_system_generated` is off), and a label or hidden setting that no fixture file installs.
The platform's own customizations live only in the fixture files of the applications.

The upgrade report runs before an upgrade of a customized tenant (X-21). It lists every field of
the tenant and names what an upgrade can break. Run it with
`bench --site <site> execute platform_core.access.tenant_customizations.upgrade_report`.
"""

from collections import Counter

import frappe
from frappe import _

from platform_core.access import customization, tenant_admin

FORMAT = "platform_core.tenant_customizations"
VERSION = 1
FIELD_PREFIX = "custom_"
# The settings of a field the file carries. The guard of `tenant_admin` refuses the code
# settings (`fetch_from`, `depends_on` …), so the file does not carry them either.
FIELD_KEYS = (
	"dt",
	"fieldname",
	"label",
	"fieldtype",
	"options",
	"insert_after",
	"reqd",
	"hidden",
	"read_only",
	"unique",
	"in_list_view",
	"in_standard_filter",
	"bold",
	"default",
	"description",
)
REQUIRED_FIELD_KEYS = ("dt", "fieldname", "fieldtype")
PROPERTY_KEYS = ("doctype", "fieldname", "property", "value")


def _tenant_fields(doctype: str | None = None) -> list[dict]:
	filters = {"is_system_generated": 0, "fieldname": ("like", FIELD_PREFIX + "%")}
	if doctype:
		filters["dt"] = doctype
	# The tenant's own fields. The caller's right was checked before (exception to G-3).
	# list-limit: only the tenant's own fields; each type holds at most tenant_admin.CUSTOM_FIELD_LIMIT (50).
	return frappe.get_all(
		"Custom Field", filters=filters, fields=list(FIELD_KEYS), order_by="dt asc, idx asc, fieldname asc"
	)


def _tenant_properties(doctype: str | None = None) -> list[dict]:
	filters = {
		"doctype_or_field": "DocField",
		"property": ("in", list(customization.PROPERTIES)),
		"is_system_generated": 0,
	}
	if doctype:
		filters["doc_type"] = doctype
	locked = customization.fixture_keys()
	# Only the label and hidden settings. A `permlevel` record is never read (exception to G-3).
	# list-limit: only the label and hidden settings of the tenant's own fields, which CUSTOM_FIELD_LIMIT caps.
	rows = frappe.get_all(
		"Property Setter",
		filters=filters,
		fields=["doc_type", "field_name", "property", "value"],
		order_by="doc_type asc, field_name asc, property asc",
	)
	return [
		{"doctype": row.doc_type, "fieldname": row.field_name, "property": row.property, "value": row.value}
		for row in rows
		if (row.doc_type, row.field_name, row.property) not in locked
	]


def _plain_field(row) -> dict:
	"""One field of the file. An empty setting is left out, so the file stays short."""
	return {key: row[key] for key in FIELD_KEYS if row.get(key) not in (None, "", 0)}


def _open_types(rows: list[dict], key: str) -> list[dict]:
	"""A Tenant Admin sees only the business types. A System Manager sees every type."""
	if tenant_admin._trusted():
		return rows
	return [row for row in rows if tenant_admin.grantable_type(row[key])]


def export_customizations(doctype: str | None = None) -> dict:
	"""The tenant's fields and settings as one record that `import_customizations` reads."""
	tenant_admin.require_manager()
	if doctype and not tenant_admin._trusted() and not tenant_admin.grantable_type(doctype):
		tenant_admin._deny(_("Only a System Manager can customize {0}.").format(doctype))
	fields = _open_types([_plain_field(row) for row in _tenant_fields(doctype)], "dt")
	properties = _open_types(_tenant_properties(doctype), "doctype")
	return {"format": FORMAT, "version": VERSION, "fields": fields, "properties": properties}


def _invalid(message: str) -> None:
	frappe.throw(message, frappe.ValidationError)


def _check_file(export_file) -> tuple[list[dict], list[dict]]:
	"""The whole file is checked before the first write. A field adds a table column, and the
	database keeps a column even when the request fails later."""
	if not isinstance(export_file, dict) or export_file.get("format") != FORMAT:
		_invalid(_("The file is not a customization export."))
	if export_file.get("version") != VERSION:
		_invalid(_("The file version {0} is not supported.").format(export_file.get("version")))
	fields, properties = export_file.get("fields"), export_file.get("properties")
	if not isinstance(fields, list) or not isinstance(properties, list):
		_invalid(_("The fields and the properties of the file must be lists."))
	for row in fields:
		if not isinstance(row, dict) or set(row) - set(FIELD_KEYS):
			_invalid(_("A field of the file has a setting that cannot be imported."))
		if any(not isinstance(row.get(key), str) or not row.get(key) for key in REQUIRED_FIELD_KEYS):
			_invalid(_("A field of the file has no type, name or field type."))
		if not row["fieldname"].startswith(FIELD_PREFIX):
			_invalid(_("The field name {0} must start with {1}.").format(row["fieldname"], FIELD_PREFIX))
	for row in properties:
		if not isinstance(row, dict) or set(row) != set(PROPERTY_KEYS):
			_invalid(_("A property of the file has wrong keys."))
		if row["property"] not in customization.PROPERTIES:
			_invalid(_("Only the label and the hidden flag of a field can be imported."))
	# Every type is checked first, so a closed type stops the file before any write.
	if not tenant_admin._trusted():
		for doctype in {row["dt"] for row in fields} | {row["doctype"] for row in properties}:
			if not tenant_admin.grantable_type(doctype):
				tenant_admin._deny(_("Only a System Manager can customize {0}.").format(doctype))
	return fields, properties


def import_customizations(export_file) -> dict:
	"""Writes the fields and the settings of an export. A field that exists is updated.

	Every record goes through the normal permission check and the guards of G-97 and G-153.
	"""
	tenant_admin.require_manager()
	fields, properties = _check_file(export_file)
	for row in fields:
		name = frappe.db.get_value("Custom Field", {"dt": row["dt"], "fieldname": row["fieldname"]})
		if name:
			doc = frappe.get_doc("Custom Field", name)
			doc.update({key: row.get(key) for key in FIELD_KEYS if key not in ("dt", "fieldname")})
			doc.save()
		else:
			frappe.get_doc({"doctype": "Custom Field", **row}).insert()
	for row in properties:
		customization.set_field_property(row["doctype"], row["fieldname"], row["property"], row["value"])
	frappe.clear_cache()
	return {"fields": len(fields), "properties": len(properties)}


def _field_problems(row, counts: dict) -> list[str]:
	"""What an upgrade of the applications can break for one tenant field."""
	if not frappe.db.exists("DocType", row.dt):
		return ["missing_doctype"]
	problems = []
	# A standard field of the same name would take the column after the upgrade.
	if frappe.db.exists("DocField", {"parent": row.dt, "fieldname": row.fieldname}):
		problems.append("name_clash")
	if row.insert_after and not frappe.get_meta(row.dt).has_field(row.insert_after):
		problems.append("insert_after_missing")
	if counts[row.dt] > tenant_admin.CUSTOM_FIELD_LIMIT:
		problems.append("over_limit")
	return problems


def upgrade_report() -> dict:
	"""The tenant's fields and settings before an upgrade (X-21). Only a System Manager reads it."""
	if not tenant_admin._trusted():
		tenant_admin._deny(_("Only a System Manager can read the upgrade report."))
	rows = _tenant_fields()
	# The count of every type's tenant fields is system data (exception to G-3).
	# list-limit: one short type name per custom field, counted for the upgrade report.
	counts = dict(Counter(frappe.get_all("Custom Field", filters={"is_system_generated": 0}, pluck="dt")))
	fields = [
		{
			"doctype": row.dt,
			"fieldname": row.fieldname,
			"label": row.label,
			"fieldtype": row.fieldtype,
			"insert_after": row.insert_after,
			"problems": _field_problems(row, counts),
		}
		for row in rows
	]
	return {
		"site": frappe.local.site,
		"limit": tenant_admin.CUSTOM_FIELD_LIMIT,
		"counts": counts,
		"fields": fields,
		"properties": _tenant_properties(),
	}
