# SPDX-License-Identifier: MIT
"""CC-P719: the per-site snapshot and history of a tenant customization upgrade.

`before_migrate` saves a snapshot of the tenant's own fields and settings, the app versions it
migrates to and its start time. An interrupted migration leaves the snapshot. The next
`before_migrate` reconciles it with the live rows, so a later change of the tenant survives a
return to an older release. `after_migrate` appends every finished upgrade to the history.
"""

import importlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import frappe
from frappe.utils import cint

_SNAPSHOT_FILE = "platform_upgrade_customizations.json"
_HISTORY_FILE = "platform_upgrade_customization_history.jsonl"
# The settings of a tenant field a release file can write: `FIELD_KEYS` without the two keys,
# with the `length` and the `permlevel` the export file does not carry.
VALUE_KEYS = (
	"label", "fieldtype", "options", "insert_after", "reqd", "hidden", "read_only", "unique",
	"in_list_view", "in_standard_filter", "bold", "default", "description", "length", "permlevel",
)
# A field or a setting that is not on the site; a release can remove one by adopting the field.
ABSENT = type("Absent", (), {"__repr__": lambda self: "ABSENT"})()
_PRESENT = "present"
# Settings of a Property Setter that decide which stored values a field keeps.
SETTER_PROPERTIES = ("fieldtype", "options", "length")
# Settings a standard field takes over from the tenant field of the same name.
ADOPTED_PROPERTIES = {
	"reqd": "Check", "default": "Text", "read_only": "Check", "unique": "Check", "description": "Text", "permlevel": "Int"
}


def same_setting(left: object, right: object) -> bool:
	if left is ABSENT or right is ABSENT:
		return left is right
	return str(left or "").strip() == str(right or "").strip() or (
		left in (None, "", 0) and right in (None, "", 0)
	)


def keep_value(snapshot: object, live: object, app_values: list) -> object:
	"""The one rule of a reconciled snapshot: a live value that equals a value of the release
	file is the release's write, so the snapshot value comes back. Any other live value is a later
	change of the tenant and wins. `ABSENT` stands for a deleted field or setting."""
	return snapshot if any(same_setting(live, written) for written in app_values) else live


def read_json(path: Path) -> object:
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except FileNotFoundError:
		return None


def utc_now() -> str:
	return datetime.now(UTC).isoformat(timespec="seconds")


def _app_writes(candidates: list[dict], tenant_fields: set) -> tuple[dict, dict]:
	"""What the release of an unfinished snapshot writes: field values and Property Setter values.

	A standard field of the release adopts a tenant field: it deletes the Custom Field and its
	Property Setters, so `ABSENT` is the release's value of both.
	"""
	fields: dict[tuple, dict[str, list]] = {}
	properties: dict[tuple, list] = {}
	for candidate in candidates:
		key = (candidate["dt"], candidate["fieldname"])
		if candidate.get("source") == "doctype":
			if key in tenant_fields:
				fields.setdefault(key, {}).setdefault(_PRESENT, []).append(ABSENT)
				properties.setdefault(key, []).append(ABSENT)
		elif candidate.get("setter"):
			for name, setting in candidate["setter"].items():
				properties.setdefault((*key, name), []).append(setting)
		else:
			written = fields.setdefault(key, {})
			written.setdefault(_PRESENT, []).append(_PRESENT)
			for name in VALUE_KEYS:
				# Frappe deletes a fixture record and inserts it again: a key it lacks becomes empty.
				if name in candidate or candidate.get("source") == "fixture":
					written.setdefault(name, []).append(candidate.get(name))
	return fields, properties


def _plain(setting: object) -> object:
	return None if setting is ABSENT else setting


def live_state(port, stored: dict | None) -> dict:
	"""The live rows an unfinished snapshot is reconciled with.

	A release file may write a tenant field or setting with `is_system_generated` on. That row is
	still on the site, so the rows of the snapshot keys are read without the flag.
	"""
	live = {"site": port.site_name(), "fields": port.tenant_fields(), "properties": port.tenant_properties()}
	if stored is None:
		return live
	found = port.live_rows(
		{(row["dt"], row["fieldname"]) for row in stored.get("fields", ())},
		{(row["doctype"], row["fieldname"], row["property"]) for row in stored.get("properties", ())},
	)
	fields = {(row["dt"], row["fieldname"]): row for row in [*live["fields"], *found["fields"]]}
	properties = {
		(row["doctype"], row["fieldname"], row["property"]): row for row in [*live["properties"], *found["properties"]]
	}
	return {**live, "fields": list(fields.values()), "properties": list(properties.values())}


def reconcile_snapshot(stored: dict, live: dict) -> tuple[dict, list[dict]]:
	"""Merge an unfinished snapshot with the live rows; `keep_value` decides every setting.

	The rule covers every value of `VALUE_KEYS`, the label and hidden settings, empty values and
	deleted rows. A field or a setting the tenant deleted does not come back.
	"""
	old_fields = {(row["dt"], row["fieldname"]): row for row in stored.get("fields", ())}
	live_fields = {(row["dt"], row["fieldname"]): row for row in live["fields"]}
	field_writes, property_writes = _app_writes(stored.get("app_writes", []), set(old_fields))
	changes: list[dict] = []

	def decide(target: tuple, setting: str, snapshot: object, now: object, app_values: list) -> object:
		kept = keep_value(snapshot, now, app_values)
		if not same_setting(snapshot, now):
			changes.append(
				{
					"doctype": target[0],
					"fieldname": target[1],
					"setting": setting,
					"snapshot": _plain(snapshot),
					"live": _plain(now),
					"kept": "live" if kept is now else "snapshot",
				}
			)
		return kept

	fields = []
	for key in sorted(set(old_fields) | set(live_fields)):
		old, row = old_fields.get(key, ABSENT), live_fields.get(key, ABSENT)
		written = field_writes.get(key, {})
		present = decide(
			key, _PRESENT, ABSENT if old is ABSENT else _PRESENT,
			ABSENT if row is ABSENT else _PRESENT, written.get(_PRESENT, []),
		)
		if present is ABSENT or ABSENT in (old, row):
			if present is not ABSENT:
				fields.append(old if row is ABSENT else row)
			continue
		merged = dict(row)
		for name in sorted((set(old) | set(row)) - {"dt", "fieldname"}):
			merged[name] = decide(key, name, old.get(name), row.get(name), written.get(name, []))
		fields.append(merged)

	old_props = {(row["doctype"], row["fieldname"], row["property"]): row for row in stored.get("properties", ())}
	live_props = {(row["doctype"], row["fieldname"], row["property"]): row for row in live["properties"]}
	properties = []
	for key in sorted(set(old_props) | set(live_props)):
		old, row = old_props.get(key, {}).get("value", ABSENT), live_props.get(key, {}).get("value", ABSENT)
		app_values = [*property_writes.get(key, []), *property_writes.get(key[:2], [])]
		kept = decide(key, key[2], old, row, app_values)
		if kept is not ABSENT:
			properties.append({"doctype": key[0], "fieldname": key[1], "property": key[2], "value": kept})
	return {**stored, "fields": fields, "properties": properties}, changes


def field_setter_snapshot(port, fields: list[dict]) -> list[dict]:
	"""Every Property Setter of the tenant fields before the upgrade. Only these are the tenant's;
	a setter that `sync_fixtures` or `sync_customizations` writes later belongs to the release."""
	return [
		{"doctype": row["dt"], "fieldname": row["fieldname"], **setter}
		for row in fields
		for setter in port.field_setter_rows(row["dt"], row["fieldname"])
	]


def setters_before(snapshot: dict, key: tuple, live: list[dict]) -> list[dict]:
	"""The tenant's setters of one field; a snapshot of an older guard holds none, so the live ones count."""
	if "field_setters" not in snapshot:
		return live
	return [dict(row) for row in snapshot["field_setters"] if (row["doctype"], row["fieldname"]) == key]


def setter_level(rows: list[dict]) -> int | None:
	return next((cint(row["value"]) for row in rows if row["property"] == "permlevel"), None)


def level_snapshot(port, fields: list[dict], adopted: list) -> list[dict]:
	"""The level in effect before the upgrade of each tracked field, its own and its standard level.

	The level in effect is the permlevel Property Setter, or the field's own level without one:
	the Custom Field's level, or the standard level of a field a DocField adopted earlier.
	"""
	levels = []
	for doctype, fieldname, row in [*((row["dt"], row["fieldname"], row) for row in fields), *((*key, None) for key in adopted)]:
		standard = port.standard_docfield(doctype, fieldname)
		standard = None if standard is None else cint(standard.get("permlevel"))
		own = cint(standard) if row is None else cint(row.get("permlevel"))
		setter = setter_level(port.field_setter_rows(doctype, fieldname))
		levels.append({"doctype": doctype, "fieldname": fieldname, "level": own if setter is None else setter, "field": own, "standard": standard})
	return levels


class LevelKeeper:
	"""The one rule of a field level: an upgrade does not lower the level in effect before it.

	The target is the highest of the level before, the level after and a field level the release
	raises above the one before, or any when the field becomes standard now. A target above the
	level in place gets one permlevel setter; only a written one is recorded. So a release cannot
	lower a level it gave, the admin can; a level a release ships in every upgrade comes back.
	"""

	def __init__(self, snapshot: dict, desired: dict, preserved: list, app_settings: list) -> None:
		self._levels = {(row["doctype"], row["fieldname"]): row for row in snapshot.get("levels", ())}
		self._desired, self._preserved, self._app_settings = desired, preserved, app_settings
		self.records: dict[tuple[str, str, str], tuple[list, dict]] = {}

	def keep(self, doctype: str, fieldname: str, live: list[dict], level: int, standard: bool = True, deleted: bool = False) -> None:
		"""`level`: the standard or, not `standard`, the synced level; `deleted`: no setter is in place."""
		prior, setter = self._levels.get((doctype, fieldname)), setter_level(live)
		after = level if setter is None else setter
		in_place = level if deleted else after
		if prior is None:
			return
		before = prior["standard" if standard else "field"]
		target = max(cint(prior["level"]), after, level if before is None or level > before else 0)
		if target <= in_place:
			return
		key = (doctype, fieldname, "permlevel")
		self._desired[key] = {"doctype": doctype, "fieldname": fieldname, "property": "permlevel", "value": str(target)}
		entry = {"doctype": doctype, "fieldname": fieldname, "property": "permlevel", "before": in_place, "after": target}
		self.records[key] = (self._preserved if target == cint(prior["level"]) else self._app_settings, entry)

	def keep_adopted(self, port, adopted: list) -> list[list[str]]:
		"""Keep the level of the fields a DocField adopted earlier; return the ones still standard."""
		kept = []
		for doctype, fieldname in adopted:
			if (standard := port.standard_docfield(doctype, fieldname)) is not None:
				kept.append([doctype, fieldname])
				self.keep(doctype, fieldname, port.field_setter_rows(doctype, fieldname), cint(standard.get("permlevel")))
		return kept

	def written(self, key: tuple[str, str, str]) -> None:
		"""Record a level setter `ensure_tenant_property` wrote."""
		if key in self.records:
			self.records[key][0].append(self.records[key][1])


def adopted_setters(adopted: dict, before: list[dict], live: list[dict]) -> tuple[list[dict], dict, set]:
	"""The setters a field the standard DocField adopts gets back after `CustomField.on_trash`.

	A setter of the tenant wins over the release's setter of the same property; the release keeps
	its type, options and length. Returns the rows to write back, the field as the release brings
	it and the properties the tenant set with a setter. `LevelKeeper` decides the level.
	"""
	tenant = {row["property"]: row for row in before if row["property"] not in SETTER_PROPERTIES}
	rows = {row["property"]: row for row in live}
	release = {**adopted, **{prop: row["value"] for prop, row in rows.items() if prop not in tenant}}
	rows.update(tenant)
	rows.pop("permlevel", None)
	return list(rows.values()), release, set(tenant) | {"permlevel"}


def adopted_settings(
	field_row: dict, release: dict, desired: dict, preserved: list[dict], app_settings: list[dict], restored: set
) -> None:
	"""Keep the tenant's own settings of a field a standard DocField took over.

	`release` is the field as the release brings it, with the setters it synced. A setting the
	release brings and the tenant never set, such as a new `reqd` or a label setter, stays active
	and goes into `app_settings`. A setting in `restored` came back as the tenant's own Property
	Setter, which wins. `LevelKeeper` decides the level.
	"""
	doctype, fieldname = field_row["dt"], field_row["fieldname"]
	label = str(field_row.get("label") or "").strip()
	kept = {"label": label} if label and label != str(release.get("label") or "").strip() else {}
	if kept and "label" not in restored:
		preserved.append({"doctype": doctype, "fieldname": fieldname, "property": "label", "before": release.get("label"), "after": label})
	if cint(field_row.get("hidden")) == 1:
		kept["hidden"] = "1"
	for prop, property_type in ADOPTED_PROPERTIES.items():
		if prop == "permlevel" or prop in restored:
			continue
		tenant_value, release_value = field_row.get(prop), release.get(prop)
		if tenant_value in (None, "", 0) and release_value not in (None, "", 0):
			app_settings.append({"doctype": doctype, "fieldname": fieldname, "property": prop, "before": tenant_value, "after": release_value})
		if tenant_value in (None, "", 0) or same_setting(tenant_value, release_value):
			continue
		kept[prop] = str(cint(tenant_value)) if property_type == "Check" else str(tenant_value)
		preserved.append({"doctype": doctype, "fieldname": fieldname, "property": prop, "before": release_value, "after": tenant_value})
	for prop, kept_setting in kept.items():
		if prop not in restored:
			desired.setdefault((doctype, fieldname, prop), {"doctype": doctype, "fieldname": fieldname, "property": prop, "value": kept_setting})


def discard_snapshot(port) -> dict:
	"""Drop an unfinished snapshot an operator no longer wants restored, with a history line."""
	snapshot = port.load_snapshot()
	if snapshot is None:
		return {"discarded": False}
	entry = {
		"site": port.site_name(),
		"started_at": snapshot.get("started_at"),
		"discarded_at": utc_now(),
		"target_versions": snapshot.get("target_versions", {}),
		"discarded": True,
	}
	port.record_upgrade(entry)
	port.clear_snapshot()
	return entry


class SiteUpgradeStore:
	"""Site storage of the snapshot, the upgrade history and the setters of an adopted field."""

	@staticmethod
	def _snapshot_path() -> Path:
		return Path(frappe.get_site_path("private", _SNAPSHOT_FILE))

	def save_snapshot(self, snapshot: dict) -> None:
		"""Write `snapshot` into the site folder; a crash mid-write leaves the old file whole."""
		path = self._snapshot_path()
		path.parent.mkdir(parents=True, exist_ok=True)
		partial = path.with_suffix(".partial")
		partial.write_text(json.dumps(snapshot, sort_keys=True, default=str), encoding="utf-8")
		os.replace(partial, path)

	def load_snapshot(self) -> dict | None:
		"""Return the unfinished snapshot of the active site, or None."""
		stored = read_json(self._snapshot_path())
		return stored if isinstance(stored, dict) else None

	def clear_snapshot(self) -> None:
		"""Delete the snapshot once the restore is committed; a rolled back restore keeps it."""
		path = self._snapshot_path()
		frappe.db.after_commit.add(lambda: path.unlink(missing_ok=True))

	def live_rows(self, field_keys: set, property_keys: set) -> dict:
		"""Return the live rows of the snapshot keys whatever their `is_system_generated` flag."""
		doctypes = sorted({key[0] for key in field_keys | property_keys})
		# list-limit: only the snapshot's types. The query reads their app fields too; the
		# tenant_admin.CUSTOM_FIELD_LIMIT (50) cap counts only the tenant's own fields of a type.
		fields = frappe.get_all(
			"Custom Field", filters={"dt": ("in", doctypes)}, fields=["dt", "fieldname", *VALUE_KEYS]
		) if doctypes else []
		# list-limit: only the field settings of the snapshot's types.
		setters = frappe.get_all(
			"Property Setter",
			filters={"doctype_or_field": "DocField", "doc_type": ("in", doctypes)},
			fields=["doc_type", "field_name", "property", "value"],
		) if doctypes else []
		return {
			"fields": [dict(row) for row in fields if (row["dt"], row["fieldname"]) in field_keys],
			"properties": [
				{"doctype": row.doc_type, "fieldname": row.field_name, "property": row.property, "value": row.value}
				for row in setters
				if (row.doc_type, row.field_name, row.property) in property_keys
			],
		}

	def app_versions(self) -> dict[str, str]:
		"""Return `__version__` of each installed app on disk, or "" when an app has none."""
		versions = {}
		for app_name in frappe.get_installed_apps():
			try:
				versions[app_name] = str(getattr(importlib.import_module(app_name), "__version__", ""))
			except ImportError:
				versions[app_name] = ""
		return versions

	def record_upgrade(self, entry: dict) -> None:
		"""Append `entry` as one JSON line to the site's upgrade history in the private folder."""
		path = Path(frappe.get_site_path("private", _HISTORY_FILE))
		path.parent.mkdir(parents=True, exist_ok=True)
		with path.open("a", encoding="utf-8") as history:
			history.write(json.dumps(entry, sort_keys=True, default=str) + "\n")

	def upgrade_history(self, limit: int = 5) -> list[dict]:
		"""Return the last `limit` finished upgrades of the site."""
		path = Path(frappe.get_site_path("private", _HISTORY_FILE))
		lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
		return [json.loads(line) for line in lines[-limit:] if line.strip()]

	def adopted_fields(self) -> set[tuple[str, str]]:
		"""Return every tenant field a standard DocField adopted in an earlier upgrade of the site."""
		path = Path(frappe.get_site_path("private", _HISTORY_FILE))
		lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
		return {tuple(key) for line in lines if line.strip() for key in json.loads(line).get("adopted_fields", ())}

	def field_setter_rows(self, doctype: str, fieldname: str) -> list[dict]:
		"""Return every DocField Property Setter of one field, as `CustomField.on_trash` deletes them."""
		# list-limit: at most one row for each property of one field.
		rows = frappe.get_all(
			"Property Setter",
			filters={"doctype_or_field": "DocField", "doc_type": doctype, "field_name": fieldname},
			fields=["property", "value", "property_type", "is_system_generated"],
			order_by="property asc",
		)
		return [dict(row) for row in rows]

	def field_setters(self, doctype: str, fieldname: str) -> dict:
		"""Return the stored type, options and length Property Setters of one field."""
		return {
			row["property"]: cint(row["value"]) if row["property"] == "length" else row["value"]
			for row in self.field_setter_rows(doctype, fieldname)
			if row["property"] in SETTER_PROPERTIES
		}

	def restore_field_setters(self, doctype: str, fieldname: str, rows: list[dict]) -> list[dict]:
		"""Write back the setters `CustomField.on_trash` deleted; return the ones that cannot apply."""
		failed = []
		for row in rows:
			try:
				doc = frappe.get_doc(
					{
						"doctype": "Property Setter",
						"doctype_or_field": "DocField",
						"doc_type": doctype,
						"field_name": fieldname,
						"property": row["property"],
						"value": row["value"],
						"property_type": row.get("property_type") or "Data",
						"is_system_generated": cint(row.get("is_system_generated")),
					}
				)
				doc.flags.validate_fields_for_doctype = False
				doc.insert()
			except (frappe.ValidationError, frappe.PermissionError) as error:
				failed.append(
					{
						"doctype": doctype,
						"fieldname": fieldname,
						"property": row["property"],
						"value": row["value"],
						"reason": type(error).__name__,
					}
				)
		frappe.clear_cache(doctype=doctype)
		return failed
