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

import logging
from collections import Counter
from pathlib import Path
from typing import Protocol

import frappe
from frappe import _
from frappe.utils import cint

from platform_core.access import customization, tenant_admin
from platform_core.access.upgrade_snapshot import (
	SETTER_PROPERTIES as _SETTER_PROPERTIES,
	VALUE_KEYS,
	SiteUpgradeStore,
	discard_snapshot,
	live_state,
	read_json,
	reconcile_snapshot,
	same_setting,
	utc_now,
)

_LOG = logging.getLogger(__name__)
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


def _field_problems(row, counts: dict, conflict_targets: set[tuple[str, str]] | None = None) -> list[str]:
	"""What an upgrade of the applications can break for one tenant field."""
	if not frappe.db.exists("DocType", row.dt):
		return ["missing_doctype"]
	problems = []
	# A standard field of the same name would take the column after the upgrade.
	if frappe.db.exists("DocField", {"parent": row.dt, "fieldname": row.fieldname}):
		problems.append("name_clash")
	if conflict_targets and (row.dt, row.fieldname) in conflict_targets:
		problems.append("fieldtype_conflict")
	if row.insert_after and not frappe.get_meta(row.dt).has_field(row.insert_after):
		problems.append("insert_after_missing")
	if counts[row.dt] > tenant_admin.CUSTOM_FIELD_LIMIT:
		problems.append("over_limit")
	return problems


# Settings a standard field takes over from the tenant field of the same name.
ADOPTED_PROPERTIES = {
	"reqd": "Check", "default": "Text", "read_only": "Check", "unique": "Check", "description": "Text", "permlevel": "Int"
}
_TEXT_WIDENING: dict[str, frozenset[str]] = {
	"Data": frozenset({"Small Text", "Text", "Long Text"}),
	"Small Text": frozenset({"Text", "Long Text"}),
	"Text": frozenset({"Long Text"}),
}
_DECIMAL_GROUP = frozenset({"Currency", "Float", "Percent"})
_VARCHAR_TYPES = frozenset({"Data", "Link", "Select"})


def _effective_length(field_spec: dict) -> int:
	explicit = cint(field_spec.get("length"))
	if explicit > 0:
		return explicit
	fieldtype = str(field_spec.get("fieldtype") or "").strip()
	if fieldtype in _VARCHAR_TYPES:
		return 140
	if fieldtype in _DECIMAL_GROUP:
		return 21
	return 0


def _select_options(raw_options: object) -> set[str]:
	if not isinstance(raw_options, str):
		return set()
	return {line.strip() for line in raw_options.splitlines() if line.strip()}


def is_compatible_fieldtype_change(current_field: dict, incoming_field: dict) -> bool:
	"""Return True when changing `current_field` to `incoming_field` preserves stored values."""
	current_type = str(current_field.get("fieldtype") or "").strip()
	incoming_type = str(incoming_field.get("fieldtype") or "").strip()
	if not current_type or not incoming_type:
		return False
	if current_type == incoming_type:
		if current_type == "Link":
			current_target = str(current_field.get("options") or "").strip()
			incoming_target = str(incoming_field.get("options") or "").strip()
			if current_target and incoming_target != current_target:
				return False
		elif current_type == "Select":
			existing_choices = _select_options(current_field.get("options"))
			incoming_choices = _select_options(incoming_field.get("options"))
			if existing_choices and not existing_choices.issubset(incoming_choices):
				return False
		if current_type in _VARCHAR_TYPES or current_type in _DECIMAL_GROUP:
			if _effective_length(incoming_field) < _effective_length(current_field):
				return False
		return True
	if incoming_type in _TEXT_WIDENING.get(current_type, frozenset()):
		return True
	if current_type == "Select":
		if incoming_type in frozenset({"Small Text", "Text", "Long Text"}):
			return True
		if incoming_type == "Data":
			return _effective_length(incoming_field) >= _effective_length(current_field)
	if current_type in _DECIMAL_GROUP and incoming_type in _DECIMAL_GROUP:
		return _effective_length(incoming_field) >= _effective_length(current_field)
	return False


class CustomizationUpgradeConflictError(frappe.ValidationError):
	"""Raised before schema migration when an incoming upgrade conflicts with tenant customizations."""

	def __init__(self, message: str, conflicts: list[dict] | tuple[dict, ...] = ()) -> None:
		super().__init__(message)
		self.conflicts: tuple[dict, ...] = tuple(dict(entry) for entry in conflicts)


class CustomizationUpgradePort(Protocol):
	"""Domain port isolating customization upgrade checks and reconciliation from Frappe."""

	def site_name(self) -> str:
		"""Return the current tenant site identifier."""

	def tenant_fields(self) -> list[dict]:
		"""Return the tenant's own Custom Field rows."""

	def tenant_properties(self) -> list[dict]:
		"""Return the tenant's unlocked label and hidden Property Setter rows."""

	def current_field(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the pre-upgrade field definition on `doctype`, or None."""

	def incoming_fields(self, target_doctypes: set[str]) -> list[dict]:
		"""Return incoming application field definitions touching `target_doctypes`."""

	def field_setters(self, doctype: str, fieldname: str) -> dict:
		"""Return the stored type, options and length Property Setters of one field."""

	def field_setter_rows(self, doctype: str, fieldname: str) -> list[dict]:
		"""Return every Property Setter row of one field (`property`, `value`, type and flag)."""

	def file_backed_doctypes(self, target_doctypes: set[str]) -> set[str]:
		"""Return the target types an application file defines."""

	def save_snapshot(self, snapshot: dict) -> None:
		"""Persist the pre-upgrade tenant customization snapshot for the active site."""

	def load_snapshot(self) -> dict | None:
		"""Return the unfinished snapshot of the active site, or None."""

	def clear_snapshot(self) -> None:
		"""Delete the snapshot of the active site after a successful restore."""

	def app_versions(self) -> dict[str, str]:
		"""Return the versions of the installed apps the running code migrates to."""

	def record_upgrade(self, entry: dict) -> None:
		"""Append one finished upgrade, with the before and after settings, to the site's history."""

	def standard_docfield(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the standard DocField definition after schema sync, or None."""

	def delete_duplicate_custom_field(self, doctype: str, fieldname: str) -> bool:
		"""Delete a Custom Field row that was compatibly adopted into a standard DocField."""

	def ensure_tenant_custom_field(self, field_row: dict) -> bool:
		"""Restore a tenant Custom Field that migration overwrote."""

	def ensure_tenant_property(self, property_row: dict) -> bool | str:
		"""Restore a tenant label or hidden Property Setter; a reason string when it cannot apply."""

	def restore_field_setters(self, doctype: str, fieldname: str, rows: list[dict]) -> list[dict]:
		"""Write back every setter a Custom Field delete removed; return the rows that cannot apply."""

	def live_rows(self, field_keys: set, property_keys: set) -> dict:
		"""Return the live rows of the snapshot keys whatever their `is_system_generated` flag."""


def _incoming_entry(app_name: str, source: str, doctype_name: str, spec: dict) -> dict:
	return {
		"app": app_name,
		"source": source,
		"dt": doctype_name,
		"fieldname": str(spec["fieldname"]),
		**{key: spec[key] for key in VALUE_KEYS if key in spec},
		"fieldtype": str(spec["fieldtype"]),
	}


def _setter_entry(app_name: str, source: str, doctype_name: str, setter: dict) -> dict | None:
	"""One incoming field Property Setter of a release (type, options, length, label, hidden), or None."""
	prop = setter.get("property")
	if (
		(prop not in _SETTER_PROPERTIES and prop not in customization.PROPERTIES)
		or setter.get("doctype_or_field") not in (None, "", "DocField")
		or not setter.get("field_name")
		or setter.get("value") in (None, "")
	):
		return None
	setting = cint(setter["value"]) if prop == "length" else str(setter["value"])
	return {
		"app": app_name,
		"source": source,
		"dt": doctype_name,
		"fieldname": str(setter["field_name"]),
		"fieldtype": setting if prop == "fieldtype" else None,
		"setter": {prop: setting},
	}


def _shapes(candidate: dict) -> bool:
	"""True for a full field definition or a setter that changes the stored values of a field."""
	return not candidate.get("setter") or any(key in _SETTER_PROPERTIES for key in candidate["setter"])


def _overrides(candidate: dict) -> dict | None:
	"""The settings a Property Setter candidate changes, or None for a full field definition."""
	if candidate.get("setter"):
		return dict(candidate["setter"])
	if candidate.get("type_only"):
		return {"fieldtype": candidate["fieldtype"]}
	return None


def _apply_setters(spec: dict, setters: dict) -> dict:
	"""Frappe applies Property Setters on top of a field (`Meta.apply_property_setters`)."""
	merged = {**spec, **{key: setters[key] for key in _SETTER_PROPERTIES if key in setters}}
	merged["length"] = cint(merged.get("length"))
	return merged


class SiteCustomizationSource(SiteUpgradeStore):
	"""Frappe site adapter implementing `CustomizationUpgradePort`."""

	def site_name(self) -> str:
		"""Return the active Frappe site host name."""
		return str(getattr(frappe.local, "site", "") or "")

	def tenant_fields(self) -> list[dict]:
		"""Return the tenant's own Custom Fields with length included for compatibility checks."""
		filters = {"is_system_generated": 0, "fieldname": ("like", FIELD_PREFIX + "%")}
		# list-limit: only the tenant's own fields; each type holds at most tenant_admin.CUSTOM_FIELD_LIMIT (50).
		rows = frappe.get_all(
			"Custom Field",
			filters=filters,
			fields=["dt", "fieldname", *VALUE_KEYS],
			order_by="dt asc, idx asc, fieldname asc",
		)
		return [dict(row) for row in rows]

	def tenant_properties(self) -> list[dict]:
		"""Return the tenant's unlocked label and hidden Property Setter rows."""
		return [dict(row) for row in _tenant_properties()]

	def current_field(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the active field definition on `doctype`, or None if absent."""
		if not frappe.db.exists("DocType", doctype):
			return None
		field_meta = frappe.get_meta(doctype).get_field(fieldname)
		if field_meta is None:
			return None
		return {
			"fieldname": field_meta.fieldname,
			"fieldtype": field_meta.fieldtype,
			"options": getattr(field_meta, "options", None),
			"length": cint(getattr(field_meta, "length", 0)),
			"label": getattr(field_meta, "label", None),
			"is_custom_field": cint(getattr(field_meta, "is_custom_field", 0)),
		}

	def file_backed_doctypes(self, target_doctypes: set[str]) -> set[str]:
		"""Return the target types an application file defines (`custom` is off)."""
		if not target_doctypes:
			return set()
		# list-limit: only the types that hold a tenant field or setting.
		names = frappe.get_all(
			"DocType", filters={"name": ("in", sorted(target_doctypes)), "custom": 0}, pluck="name"
		)
		return set(names)

	def incoming_fields(self, target_doctypes: set[str]) -> list[dict]:
		"""Read incoming field definitions for `target_doctypes` from installed apps on disk."""
		if not target_doctypes:
			return []
		scrubbed_targets = {doctype: frappe.scrub(doctype) for doctype in sorted(target_doctypes)}
		collected: list[dict] = []
		seen_files: set[Path] = set()
		for app_name in frappe.get_installed_apps():
			app_root = Path(frappe.get_app_path(app_name))
			module_dirs = self._module_directories(app_name, app_root)
			bases = [app_root, *(app_root / directory for directory in sorted(module_dirs) if directory)]
			self._collect_doctype_files(app_name, bases, scrubbed_targets, seen_files, collected)
			self._collect_custom_files(app_name, bases, target_doctypes, seen_files, collected)
			self._collect_fixture_files(app_name, app_root, target_doctypes, seen_files, collected)
			self._collect_hook_fields(app_name, target_doctypes, collected)
		return collected

	def standard_docfield(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the standard DocField row on `doctype` after schema sync, or None."""
		found = frappe.db.get_value(
			"DocField",
			{"parent": doctype, "fieldname": fieldname},
			["fieldname", "fieldtype", "label", "options", "length", *ADOPTED_PROPERTIES],
			as_dict=True,
		)
		return dict(found) if found else None

	def delete_duplicate_custom_field(self, doctype: str, fieldname: str) -> bool:
		"""Remove a Custom Field row after compatible adoption into a standard DocField."""
		custom_name = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": fieldname})
		if not custom_name:
			return False
		frappe.delete_doc("Custom Field", custom_name, force=True)
		frappe.clear_cache(doctype=doctype)
		return True

	def ensure_tenant_custom_field(self, field_row: dict) -> bool:
		"""Restore a tenant Custom Field overwritten during migration."""
		doctype = field_row["dt"]
		if not frappe.db.exists("DocType", doctype):
			return False
		custom_name = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": field_row["fieldname"]})
		editable_keys = VALUE_KEYS
		if custom_name:
			doc = frappe.get_doc("Custom Field", custom_name)
			desired = {key: field_row.get(key) for key in editable_keys}
			current_spec = {
				"fieldtype": doc.get("fieldtype"),
				"options": doc.get("options"),
				"length": cint(doc.get("length")),
			}
			if is_compatible_fieldtype_change(field_row, current_spec) and not is_compatible_fieldtype_change(
				current_spec, field_row
			):
				for widened_key in ("fieldtype", "options", "length"):
					desired[widened_key] = doc.get(widened_key)
			# A release may raise the level of the field; the higher level stays.
			desired["permlevel"] = max(cint(desired.get("permlevel")), cint(doc.get("permlevel")))
			changed = cint(doc.get("is_system_generated")) != 0
			for key in editable_keys:
				current_attr = doc.get(key)
				target_attr = desired.get(key)
				if current_attr in (None, "", 0) and target_attr in (None, "", 0):
					continue
				if current_attr != target_attr:
					changed = True
					break
			if not changed:
				return False
			doc.update(desired)
			doc.is_system_generated = 0
			doc.save()
			frappe.clear_cache(doctype=doctype)
			return True
		payload = {key: field_row[key] for key in ("dt", "fieldname", *VALUE_KEYS) if field_row.get(key) not in (None, "", 0)}
		frappe.get_doc({"doctype": "Custom Field", **payload, "is_system_generated": 0}).insert()
		frappe.clear_cache(doctype=doctype)
		return True

	def ensure_tenant_property(self, property_row: dict) -> bool | str:
		"""Restore a tenant label, hidden or adopted field setting overwritten during migration.

		A setting that cannot apply returns the reason, so the guard records it in the history.
		"""
		doctype = property_row["doctype"]
		fieldname = property_row["fieldname"]
		prop = property_row["property"]
		desired_text = str(property_row["value"])
		property_type = customization.PROPERTIES.get(prop) or ADOPTED_PROPERTIES.get(prop)
		if not property_type:
			return "property_not_restorable"
		if not frappe.db.exists("DocType", doctype):
			return "doctype_missing"
		if (doctype, fieldname, prop) in customization.fixture_keys():
			return "fixture_locked"
		field_meta = frappe.get_meta(doctype, cached=False).get_field(fieldname)
		if field_meta is None:
			return "field_missing"
		if prop == "hidden" and desired_text == "1":
			if cint(getattr(field_meta, "permlevel", 0)) > 0:
				return "hidden_permlevel"
			if bool(getattr(field_meta, "reqd", 0)) and getattr(field_meta, "default", None) in (None, ""):
				return "hidden_mandatory_without_default"
		existing = frappe.db.get_value(
			"Property Setter",
			{"doctype_or_field": "DocField", "doc_type": doctype, "field_name": fieldname, "property": prop},
			["name", "value", "is_system_generated"],
			as_dict=True,
		)
		if existing and str(existing.get("value")) == desired_text and cint(existing.get("is_system_generated")) == 0:
			return False
		doc = frappe.get_doc(
			{
				"doctype": "Property Setter",
				"doctype_or_field": "DocField",
				"doc_type": doctype,
				"field_name": fieldname,
				"property": prop,
				"value": desired_text,
				"property_type": property_type,
				"is_system_generated": 0,
			}
		)
		doc.flags.validate_fields_for_doctype = True
		doc.insert()
		frappe.clear_cache(doctype=doctype)
		return True

	@staticmethod
	def _module_directories(app_name: str, app_root: Path) -> set[str]:
		directories: set[str] = set()
		local_modules = getattr(frappe.local, "app_modules", None) or {}
		for module_name in local_modules.get(app_name) or ():
			directories.add(frappe.scrub(module_name))
		modules_file = app_root / "modules.txt"
		if modules_file.is_file():
			for raw_line in modules_file.read_text(encoding="utf-8").splitlines():
				cleaned = raw_line.strip()
				if cleaned and not cleaned.startswith("#"):
					directories.add(frappe.scrub(cleaned))
		return directories

	@staticmethod
	def _collect_doctype_files(
		app_name: str,
		bases: list[Path],
		scrubbed_targets: dict[str, str],
		seen_files: set[Path],
		collected: list[dict],
	) -> None:
		for base in bases:
			for doctype_name, scrubbed_dt in scrubbed_targets.items():
				doctype_path = base / "doctype" / scrubbed_dt / f"{scrubbed_dt}.json"
				if not doctype_path.is_file() or doctype_path in seen_files:
					continue
				seen_files.add(doctype_path)
				payload = read_json(doctype_path)
				if not isinstance(payload, dict) or payload.get("name") != doctype_name:
					continue
				for spec in payload.get("fields") or ():
					if isinstance(spec, dict) and spec.get("fieldname") and spec.get("fieldtype"):
						collected.append(_incoming_entry(app_name, "doctype", doctype_name, spec))

	@staticmethod
	def _collect_custom_files(
		app_name: str,
		bases: list[Path],
		target_doctypes: set[str],
		seen_files: set[Path],
		collected: list[dict],
	) -> None:
		for base in bases:
			custom_dir = base / "custom"
			if not custom_dir.is_dir():
				continue
			for custom_path in sorted(custom_dir.glob("*.json")):
				if custom_path in seen_files:
					continue
				seen_files.add(custom_path)
				payload = read_json(custom_path)
				if not isinstance(payload, dict) or not cint(payload.get("sync_on_migrate")):
					continue
				for spec in payload.get("custom_fields") or ():
					if not isinstance(spec, dict):
						continue
					target_dt = spec.get("dt") or payload.get("doctype")
					if target_dt in target_doctypes and spec.get("fieldname") and spec.get("fieldtype"):
						collected.append(_incoming_entry(app_name, "custom_fields", str(target_dt), spec))
				for setter in payload.get("property_setters") or ():
					if not isinstance(setter, dict):
						continue
					target_dt = setter.get("doc_type") or payload.get("doctype")
					entry = _setter_entry(app_name, "property_setter", str(target_dt), setter)
					if target_dt in target_doctypes and entry:
						collected.append(entry)

	@staticmethod
	def _collect_fixture_files(
		app_name: str,
		app_root: Path,
		target_doctypes: set[str],
		seen_files: set[Path],
		collected: list[dict],
	) -> None:
		fixtures_dir = app_root / "fixtures"
		if not fixtures_dir.is_dir():
			return
		for fixture_path in sorted(fixtures_dir.glob("*.json")):
			if fixture_path in seen_files:
				continue
			seen_files.add(fixture_path)
			parsed = read_json(fixture_path)
			records = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
			for record in records:
				if not isinstance(record, dict):
					continue
				if (
					record.get("doctype") == "Custom Field"
					and record.get("dt") in target_doctypes
					and record.get("fieldname")
					and record.get("fieldtype")
				):
					collected.append(_incoming_entry(app_name, "fixture", str(record["dt"]), record))
				elif record.get("doctype") == "Property Setter" and record.get("doc_type") in target_doctypes:
					entry = _setter_entry(app_name, "fixture", str(record["doc_type"]), record)
					if entry:
						collected.append(entry)

	@staticmethod
	def _collect_hook_fields(app_name: str, target_doctypes: set[str], collected: list[dict]) -> None:
		declared = frappe.get_hooks("app_module_fields", default={}, app_name=app_name)
		if not isinstance(declared, dict):
			return
		for doctype_name in sorted(target_doctypes):
			for spec in declared.get(doctype_name) or ():
				if isinstance(spec, dict) and spec.get("fieldname") and spec.get("fieldtype"):
					collected.append(_incoming_entry(app_name, "app_module_fields", doctype_name, spec))


class CustomizationUpgradeGuard:
	"""Domain service guarding tenant Custom Fields and Property Setters across app upgrades."""

	def __init__(self, port: CustomizationUpgradePort) -> None:
		self._port = port

	def _after_specs(self, before: dict, doctype: str, fieldname: str, candidates: list[dict]) -> list[tuple[dict, dict]]:
		"""Pair each incoming source with the effective field after the upgrade.

		The effective field is the shipped definition with the Property Setters that stay in the
		database and the setters the release ships. `before` is the effective field today.
		"""
		incoming_setters: dict = {}
		for candidate in candidates:
			incoming_setters.update(_overrides(candidate) or {})
		remaining = {**self._port.field_setters(doctype, fieldname), **incoming_setters}
		pairs = [
			(candidate, _apply_setters(candidate, remaining))
			for candidate in candidates
			if _overrides(candidate) is None
		]
		if not pairs and incoming_setters:
			first = next(candidate for candidate in candidates if _overrides(candidate) is not None)
			pairs.append((first, _apply_setters(before, incoming_setters)))
		return pairs

	def _conflicts_for(self, origin: str, before: dict, doctype: str, fieldname: str, candidates: list[dict]) -> list[dict]:
		found = []
		for candidate, after in self._after_specs(before, doctype, fieldname, candidates):
			if is_compatible_fieldtype_change(before, after):
				continue
			found.append(
				{
					"reason": "fieldtype_conflict" if before.get("fieldtype") != after.get("fieldtype") else "options_conflict",
					"origin": origin,
					"doctype": doctype,
					"fieldname": fieldname,
					"current_fieldtype": before.get("fieldtype"),
					"incoming_fieldtype": after.get("fieldtype"),
					"current_options": before.get("options"),
					"incoming_options": after.get("options"),
					"app": candidate.get("app", ""),
					"source": candidate.get("source", ""),
				}
			)
		return found

	def inspect(self, snapshot: dict | None = None) -> dict:
		"""Compare tenant customizations against incoming app fields; `snapshot` replaces the live rows."""
		site = self._port.site_name()
		fields = snapshot["fields"] if snapshot else self._port.tenant_fields()
		properties = snapshot["properties"] if snapshot else self._port.tenant_properties()
		target_doctypes = {row["dt"] for row in fields} | {row["doctype"] for row in properties}
		incoming = self._port.incoming_fields(target_doctypes)
		fields_by_target = {(row["dt"], row["fieldname"]): row for row in fields}
		incoming_by_target: dict[tuple[str, str], list[dict]] = {}
		for candidate in filter(_shapes, incoming):
			incoming_by_target.setdefault((candidate["dt"], candidate["fieldname"]), []).append(candidate)
		shipped = {candidate["dt"] for candidate in incoming if candidate.get("source") == "doctype"}
		removed_doctypes = self._port.file_backed_doctypes(target_doctypes) - shipped
		missing = [
			{"reason": "doctype_removed", "doctype": doctype, "fieldname": None} for doctype in sorted(removed_doctypes)
		]

		conflicts: list[dict] = []
		adopted_fields: list[dict] = []
		for (doctype, fieldname), field_row in sorted(fields_by_target.items()):
			candidates = incoming_by_target.get((doctype, fieldname), [])
			before = _apply_setters(field_row, self._port.field_setters(doctype, fieldname))
			found = self._conflicts_for("custom_field", before, doctype, fieldname, candidates)
			conflicts.extend(found)
			if not found:
				adopted_fields.extend(
					{
						"doctype": doctype,
						"fieldname": fieldname,
						"current_fieldtype": field_row["fieldtype"],
						"incoming_fieldtype": candidate["fieldtype"],
						"app": candidate.get("app", ""),
					}
					for candidate in candidates
					if candidate.get("source") == "doctype"
				)

		customized_standard = sorted({(row["doctype"], row["fieldname"]) for row in properties} - set(fields_by_target))
		for doctype, fieldname in customized_standard:
			if doctype in removed_doctypes:
				continue
			current_spec = self._port.current_field(doctype, fieldname)
			candidates = incoming_by_target.get((doctype, fieldname), [])
			if current_spec is None:
				missing.append({"reason": "field_missing", "doctype": doctype, "fieldname": fieldname})
				continue
			if doctype in shipped and not candidates and not cint(current_spec.get("is_custom_field")):
				missing.append({"reason": "field_removed", "doctype": doctype, "fieldname": fieldname})
			conflicts.extend(self._conflicts_for("property_setter", current_spec, doctype, fieldname, candidates))

		return {
			"site": site,
			"compatible": not conflicts,
			"conflicts": conflicts,
			"adopted_fields": adopted_fields,
			"missing_targets": missing,
		}

	def before_migrate(self) -> dict:
		"""Refuse incompatible changes and keep the snapshot until a migration finishes.

		An unfinished snapshot of an interrupted migration is reused: the live rows may already
		hold the values the interrupted run wrote.
		"""
		stored = self._port.load_snapshot()
		target_versions = self._port.app_versions()
		snapshot = live_state(self._port, stored)
		reconciled: list[dict] = []
		if stored is not None:
			snapshot, reconciled = reconcile_snapshot(stored, snapshot)
		inspection = self.inspect(snapshot)
		if not inspection["compatible"]:
			first = inspection["conflicts"][0]
			message = _(
				"Cannot upgrade {0}: field {1} on {2} has type {3}, which conflicts with incoming type {4}."
			).format(
				inspection["site"] or "site",
				first["fieldname"],
				first["doctype"],
				first["current_fieldtype"],
				first["incoming_fieldtype"],
			)
			raise CustomizationUpgradeConflictError(message, conflicts=inspection["conflicts"])
		targets = {(row["dt"], row["fieldname"]) for row in snapshot["fields"]}
		targets |= {(row["doctype"], row["fieldname"]) for row in snapshot["properties"]}
		incoming = self._port.incoming_fields({doctype for doctype, _fieldname in targets})
		# Keep the writes of an earlier interrupted release: the live rows may still hold them.
		snapshot["app_writes"] = [
			*(snapshot.get("app_writes") or []),
			*(candidate for candidate in incoming if (candidate["dt"], candidate["fieldname"]) in targets),
		]
		snapshot["reconciled"] = [*(snapshot.get("reconciled") or []), *reconciled]
		snapshot.update(target_versions=target_versions, started_at=utc_now())
		self._port.save_snapshot(snapshot)
		inspection["snapshot"] = {
			"started_at": snapshot["started_at"],
			"target_versions": target_versions,
			"rolled_back": stored is not None and stored.get("target_versions") != target_versions,
			"reconciled": reconciled,
		}
		if reconciled:
			_LOG.warning("Unfinished tenant customization snapshot reconciled: %s", reconciled)
		for entry in inspection["missing_targets"]:
			_LOG.warning("Tenant customization target missing: %s", entry)
		return inspection

	@staticmethod
	def _adopted_settings(
		field_row: dict, adopted: dict, desired: dict, preserved: list[dict], app_settings: list[dict], restored: set
	) -> None:
		"""Keep the tenant's own settings of a field a standard DocField took over.

		A setting the app brings and the tenant never set, such as a new `reqd` or `default`,
		stays active and goes into `app_settings`. A higher `permlevel` of the app stays too.
		A setting in `restored` came back as the tenant's own Property Setter, which wins.
		"""
		doctype, fieldname = field_row["dt"], field_row["fieldname"]
		label = str(field_row.get("label") or "").strip()
		kept = {"label": label} if label and label != str(adopted.get("label") or "").strip() else {}
		if cint(field_row.get("hidden")) == 1:
			kept["hidden"] = "1"
		for prop, property_type in ADOPTED_PROPERTIES.items():
			tenant_value = field_row.get(prop)
			app_higher = prop == "permlevel" and cint(adopted.get(prop)) > cint(tenant_value)
			if prop not in restored and (app_higher or (tenant_value in (None, "", 0) and adopted.get(prop) not in (None, "", 0))):
				app_settings.append({"doctype": doctype, "fieldname": fieldname, "property": prop, "before": tenant_value, "after": adopted.get(prop)})
			if prop in restored or app_higher or tenant_value in (None, "", 0) or same_setting(tenant_value, adopted.get(prop)):
				continue
			kept[prop] = str(cint(tenant_value)) if property_type == "Check" else str(tenant_value)
			preserved.append(
				{"doctype": doctype, "fieldname": fieldname, "property": prop, "before": adopted.get(prop), "after": tenant_value}
			)
		for prop, kept_setting in kept.items():
			if prop not in restored:
				desired.setdefault(
					(doctype, fieldname, prop),
					{"doctype": doctype, "fieldname": fieldname, "property": prop, "value": kept_setting},
				)

	def after_migrate(self) -> dict:
		"""Reconcile adopted Custom Fields, restore tenant customizations, then drop the snapshot."""
		snapshot = self._port.load_snapshot()
		if snapshot is None:
			return {
				"promoted_fields": 0, "restored_fields": 0, "restored_properties": 0,
				"preserved_properties": [], "app_settings": [], "dropped_properties": [],
			}
		promoted_fields = 0
		restored_fields = 0
		restored_properties = 0
		preserved: list[dict] = []
		app_settings: list[dict] = []
		desired_properties: dict[tuple[str, str, str], dict] = {
			(row["doctype"], row["fieldname"], row["property"]): dict(row)
			for row in snapshot.get("properties", ())
		}
		dropped: list[dict] = []
		for field_row in snapshot.get("fields", ()):
			doctype, fieldname = field_row["dt"], field_row["fieldname"]
			adopted = self._port.standard_docfield(doctype, fieldname)
			# The standard field is effective with the Property Setters that stay on it.
			effective = adopted and _apply_setters(adopted, self._port.field_setters(doctype, fieldname))
			if effective is not None and is_compatible_fieldtype_change(field_row, effective):
				# `CustomField.on_trash` deletes every setter of the field, its level too.
				rows = [
					row for row in self._port.field_setter_rows(doctype, fieldname)
					if row["property"] != "permlevel" or cint(row["value"]) >= cint(adopted.get("permlevel"))
				]
				if self._port.delete_duplicate_custom_field(doctype, fieldname):
					promoted_fields += 1
					if rows:
						dropped.extend(self._port.restore_field_setters(doctype, fieldname, rows))
				restored = {row["property"] for row in rows}
				self._adopted_settings(field_row, adopted, desired_properties, preserved, app_settings, restored)
			elif self._port.ensure_tenant_custom_field(field_row):
				restored_fields += 1
		for key in sorted(desired_properties):
			outcome = self._port.ensure_tenant_property(desired_properties[key])
			if isinstance(outcome, str):
				dropped.append({**desired_properties[key], "reason": outcome})
				_LOG.warning("Tenant field setting not restored: %s", dropped[-1])
			elif outcome:
				restored_properties += 1
		for entry in preserved:
			_LOG.info("Tenant field setting kept: %s", entry)
		for entry in app_settings:
			_LOG.warning("App field setting now active: %s", entry)
		summary = {
			"promoted_fields": promoted_fields,
			"restored_fields": restored_fields,
			"restored_properties": restored_properties,
			"preserved_properties": preserved,
			"app_settings": app_settings,
			"dropped_properties": dropped,
		}
		# The record is written before the snapshot goes, so a failed write leaves a rerun possible.
		self._port.record_upgrade(
			{
				"site": self._port.site_name(),
				"started_at": snapshot.get("started_at"),
				"finished_at": utc_now(),
				"target_versions": snapshot.get("target_versions", {}),
				"reconciled": snapshot.get("reconciled", []),
				**summary,
			}
		)
		self._port.clear_snapshot()
		return summary


def _require_upgrade_operator() -> None:
	if not tenant_admin._trusted():
		tenant_admin._deny(_("Only a System Manager can read the upgrade report."))


def check_upgrade_compatibility() -> dict:
	"""Inspect whether incoming application upgrades are compatible with this site's customizations."""
	_require_upgrade_operator()
	return CustomizationUpgradeGuard(SiteCustomizationSource()).inspect()


def guard_upgrade_customizations() -> dict:
	"""`before_migrate` hook stopping conflicting upgrades and snapshotting tenant customizations."""
	_require_upgrade_operator()
	return CustomizationUpgradeGuard(SiteCustomizationSource()).before_migrate()


def restore_upgrade_customizations() -> dict:
	"""`after_migrate` hook reconciling adopted fields and restoring tenant customizations."""
	_require_upgrade_operator()
	return CustomizationUpgradeGuard(SiteCustomizationSource()).after_migrate()


def discard_upgrade_snapshot() -> dict:
	"""Let a System Manager drop a stale snapshot that keeps refusing every migration.

	Run it with `bench --site <site> execute platform_core.access.tenant_customizations.discard_upgrade_snapshot`.
	"""
	_require_upgrade_operator()
	return discard_snapshot(SiteCustomizationSource())


def upgrade_report() -> dict:
	"""The tenant's fields and settings before an upgrade (X-21). Only a System Manager reads it."""
	_require_upgrade_operator()
	inspection = CustomizationUpgradeGuard(SiteCustomizationSource()).inspect()
	conflict_targets = {
		(entry["doctype"], entry["fieldname"])
		for entry in inspection["conflicts"]
		if entry.get("origin") == "custom_field"
	}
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
			"problems": _field_problems(row, counts, conflict_targets),
		}
		for row in rows
	]
	return {
		"site": frappe.local.site,
		"limit": tenant_admin.CUSTOM_FIELD_LIMIT,
		"counts": counts,
		"fields": fields,
		"properties": _tenant_properties(),
		"compatible": inspection["compatible"],
		"conflicts": inspection["conflicts"],
		"missing_targets": inspection["missing_targets"],
		"history": SiteCustomizationSource().upgrade_history(),
	}
