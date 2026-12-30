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
import copy
import json
from pathlib import Path
from typing import Protocol

import frappe
from frappe import _
from frappe.utils import cint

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


_SNAPSHOT_ATTR = "platform_upgrade_customization_snapshots"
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

	def save_snapshot(self, snapshot: dict) -> None:
		"""Persist the pre-upgrade tenant customization snapshot for the active site."""

	def pop_snapshot(self) -> dict | None:
		"""Remove and return the pre-upgrade snapshot for the active site, or None."""

	def standard_docfield(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the standard DocField definition after schema sync, or None."""

	def delete_duplicate_custom_field(self, doctype: str, fieldname: str) -> bool:
		"""Delete a Custom Field row that was compatibly adopted into a standard DocField."""

	def ensure_tenant_custom_field(self, field_row: dict) -> bool:
		"""Restore a tenant Custom Field that migration overwrote."""

	def ensure_tenant_property(self, property_row: dict) -> bool:
		"""Restore a tenant label or hidden Property Setter that migration overwrote."""


def _incoming_entry(app_name: str, source: str, doctype_name: str, spec: dict) -> dict:
	return {
		"app": app_name,
		"source": source,
		"dt": doctype_name,
		"fieldname": str(spec["fieldname"]),
		"fieldtype": str(spec["fieldtype"]),
		"options": spec.get("options"),
		"length": cint(spec.get("length")),
		"label": spec.get("label"),
		"type_only": bool(spec.get("type_only")),
	}


def _candidate_against(current_field: dict, candidate: dict) -> dict:
	"""A `fieldtype` Property Setter changes only the type; the field keeps its options and length."""
	if not candidate.get("type_only"):
		return candidate
	return {**candidate, "options": current_field.get("options"), "length": current_field.get("length")}


def _read_json(path: Path) -> object:
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except FileNotFoundError:
		return None


class SiteCustomizationSource:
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
			fields=[*FIELD_KEYS, "length"],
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
		}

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

	def save_snapshot(self, snapshot: dict) -> None:
		"""Save `snapshot` on `frappe.local` keyed by site so multi-site runs stay isolated."""
		snapshots = getattr(frappe.local, _SNAPSHOT_ATTR, None)
		if not isinstance(snapshots, dict):
			snapshots = {}
			setattr(frappe.local, _SNAPSHOT_ATTR, snapshots)
		snapshots[self.site_name()] = copy.deepcopy(snapshot)

	def pop_snapshot(self) -> dict | None:
		"""Remove and return the pre-upgrade snapshot for the active site."""
		snapshots = getattr(frappe.local, _SNAPSHOT_ATTR, None)
		if not isinstance(snapshots, dict):
			return None
		return snapshots.pop(self.site_name(), None)

	def standard_docfield(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the standard DocField row on `doctype` after schema sync, or None."""
		found = frappe.db.get_value(
			"DocField",
			{"parent": doctype, "fieldname": fieldname},
			["fieldname", "fieldtype", "label", "options", "length"],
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
		editable_keys = tuple(key for key in (*FIELD_KEYS, "length") if key not in ("dt", "fieldname"))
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
		payload = _plain_field(field_row)
		if cint(field_row.get("length")) > 0:
			payload["length"] = cint(field_row["length"])
		frappe.get_doc({"doctype": "Custom Field", **payload, "is_system_generated": 0}).insert()
		frappe.clear_cache(doctype=doctype)
		return True

	def ensure_tenant_property(self, property_row: dict) -> bool:
		"""Restore an unlocked tenant label or hidden Property Setter overwritten during migration."""
		doctype = property_row["doctype"]
		fieldname = property_row["fieldname"]
		prop = property_row["property"]
		desired_text = str(property_row["value"])
		if prop not in customization.PROPERTIES or not frappe.db.exists("DocType", doctype):
			return False
		if (doctype, fieldname, prop) in customization.fixture_keys():
			return False
		field_meta = frappe.get_meta(doctype, cached=False).get_field(fieldname)
		if field_meta is None:
			return False
		if prop == "hidden" and desired_text == "1":
			if cint(getattr(field_meta, "permlevel", 0)) > 0:
				return False
			if bool(getattr(field_meta, "reqd", 0)) and getattr(field_meta, "default", None) in (None, ""):
				return False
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
				"property_type": customization.PROPERTIES[prop],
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
				payload = _read_json(doctype_path)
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
				payload = _read_json(custom_path)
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
					if (
						target_dt in target_doctypes
						and setter.get("doctype_or_field") in (None, "", "DocField")
						and setter.get("property") == "fieldtype"
						and setter.get("field_name")
						and setter.get("value")
					):
						collected.append(
							_incoming_entry(
								app_name,
								"property_setter",
								str(target_dt),
								{"fieldname": setter["field_name"], "fieldtype": setter["value"], "type_only": True},
							)
						)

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
			parsed = _read_json(fixture_path)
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
				elif (
					record.get("doctype") == "Property Setter"
					and record.get("doc_type") in target_doctypes
					and record.get("doctype_or_field") in (None, "", "DocField")
					and record.get("property") == "fieldtype"
					and record.get("field_name")
					and record.get("value")
				):
					collected.append(
						_incoming_entry(
							app_name,
							"fixture",
							str(record["doc_type"]),
							{"fieldname": record["field_name"], "fieldtype": record["value"], "type_only": True},
						)
					)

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

	def inspect(self) -> dict:
		"""Compare tenant Custom Fields and Property Setters against incoming app field definitions."""
		site = self._port.site_name()
		fields = self._port.tenant_fields()
		properties = self._port.tenant_properties()
		target_doctypes = {row["dt"] for row in fields} | {row["doctype"] for row in properties}
		incoming = self._port.incoming_fields(target_doctypes)
		fields_by_target = {(row["dt"], row["fieldname"]): row for row in fields}
		incoming_by_target: dict[tuple[str, str], list[dict]] = {}
		for candidate in incoming:
			incoming_by_target.setdefault((candidate["dt"], candidate["fieldname"]), []).append(candidate)

		conflicts: list[dict] = []
		adopted_fields: list[dict] = []
		for (doctype, fieldname), field_row in sorted(fields_by_target.items()):
			for candidate in incoming_by_target.get((doctype, fieldname), ()):
				if not is_compatible_fieldtype_change(field_row, _candidate_against(field_row, candidate)):
					conflicts.append(
						{
							"reason": "fieldtype_conflict",
							"origin": "custom_field",
							"doctype": doctype,
							"fieldname": fieldname,
							"current_fieldtype": field_row["fieldtype"],
							"incoming_fieldtype": candidate["fieldtype"],
							"app": candidate.get("app", ""),
							"source": candidate.get("source", ""),
						}
					)
				elif candidate.get("source") == "doctype":
					adopted_fields.append(
						{
							"doctype": doctype,
							"fieldname": fieldname,
							"current_fieldtype": field_row["fieldtype"],
							"incoming_fieldtype": candidate["fieldtype"],
							"app": candidate.get("app", ""),
						}
					)

		customized_standard = sorted({(row["doctype"], row["fieldname"]) for row in properties} - set(fields_by_target))
		for doctype, fieldname in customized_standard:
			current_spec = self._port.current_field(doctype, fieldname)
			if current_spec is None:
				continue
			for candidate in incoming_by_target.get((doctype, fieldname), ()):
				if not is_compatible_fieldtype_change(current_spec, _candidate_against(current_spec, candidate)):
					conflicts.append(
						{
							"reason": "fieldtype_conflict",
							"origin": "property_setter",
							"doctype": doctype,
							"fieldname": fieldname,
							"current_fieldtype": current_spec["fieldtype"],
							"incoming_fieldtype": candidate["fieldtype"],
							"app": candidate.get("app", ""),
							"source": candidate.get("source", ""),
						}
					)

		return {
			"site": site,
			"compatible": not conflicts,
			"conflicts": conflicts,
			"adopted_fields": adopted_fields,
		}

	def before_migrate(self) -> dict:
		"""Refuse incompatible field type changes and store the pre-upgrade customization snapshot."""
		inspection = self.inspect()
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
		self._port.save_snapshot(
			{
				"site": inspection["site"],
				"fields": self._port.tenant_fields(),
				"properties": self._port.tenant_properties(),
			}
		)
		return inspection

	def after_migrate(self) -> dict:
		"""Reconcile adopted Custom Fields and restore tenant customizations after migration."""
		snapshot = self._port.pop_snapshot()
		if snapshot is None:
			return {"promoted_fields": 0, "restored_fields": 0, "restored_properties": 0}
		promoted_fields = 0
		restored_fields = 0
		restored_properties = 0
		desired_properties: dict[tuple[str, str, str], dict] = {
			(row["doctype"], row["fieldname"], row["property"]): dict(row)
			for row in snapshot.get("properties", ())
		}
		for field_row in snapshot.get("fields", ()):
			doctype, fieldname = field_row["dt"], field_row["fieldname"]
			adopted = self._port.standard_docfield(doctype, fieldname)
			if adopted is not None and is_compatible_fieldtype_change(field_row, adopted):
				if self._port.delete_duplicate_custom_field(doctype, fieldname):
					promoted_fields += 1
				field_label = str(field_row.get("label") or "").strip()
				adopted_label = str(adopted.get("label") or "").strip()
				if (doctype, fieldname, "label") not in desired_properties and field_label and field_label != adopted_label:
					desired_properties[(doctype, fieldname, "label")] = {
						"doctype": doctype,
						"fieldname": fieldname,
						"property": "label",
						"value": field_label,
					}
				if (doctype, fieldname, "hidden") not in desired_properties and cint(field_row.get("hidden")) == 1:
					desired_properties[(doctype, fieldname, "hidden")] = {
						"doctype": doctype,
						"fieldname": fieldname,
						"property": "hidden",
						"value": "1",
					}
			elif self._port.ensure_tenant_custom_field(field_row):
				restored_fields += 1
		for key in sorted(desired_properties):
			if self._port.ensure_tenant_property(desired_properties[key]):
				restored_properties += 1
		return {
			"promoted_fields": promoted_fields,
			"restored_fields": restored_fields,
			"restored_properties": restored_properties,
		}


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
	}
