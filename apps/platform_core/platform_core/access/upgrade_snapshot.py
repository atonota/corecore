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
from datetime import UTC, datetime, timezone
from pathlib import Path

import frappe

_SNAPSHOT_FILE = "platform_upgrade_customizations.json"
_HISTORY_FILE = "platform_upgrade_customization_history.jsonl"
# Field settings an app write can overwrite; a reconciled snapshot keeps the tenant value for them.
_WRITTEN_KEYS = ("label", "fieldtype", "options", "length")


def same_setting(left: object, right: object) -> bool:
	return str(left or "").strip() == str(right or "").strip() or (
		left in (None, "", 0) and right in (None, "", 0)
	)


def read_json(path: Path) -> object:
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except FileNotFoundError:
		return None


def utc_now() -> str:
	return datetime.now(UTC).isoformat(timespec="seconds")


def _app_writes(candidates: list[dict]) -> dict[tuple[str, str], dict[str, set[str]]]:
	"""The values the release of an unfinished snapshot writes, keyed by field and setting."""
	written: dict[tuple[str, str], dict[str, set[str]]] = {}
	for candidate in candidates:
		settings = {key: candidate.get(key) for key in _WRITTEN_KEYS}
		settings.update(candidate.get("setter") or {})
		for key, setting in settings.items():
			if setting not in (None, "", 0):
				written.setdefault((candidate["dt"], candidate["fieldname"]), {}).setdefault(key, set()).add(
					str(setting)
				)
	return written


def reconcile_snapshot(stored: dict, live: dict) -> tuple[dict, list[dict]]:
	"""Merge an unfinished snapshot with the live rows of a site that returned to an older release.

	A live value the interrupted release wrote goes back to the snapshot value. Any other live
	value is a later change of the tenant and wins. A snapshot field missing from the live rows
	stays only if the release writes that field; otherwise the tenant deleted it. A snapshot
	label or hidden setting missing from the live rows stays, because a release setter replaces it.
	"""
	written = _app_writes(stored.get("app_writes", []))
	changes: list[dict] = []
	old_fields = {(row["dt"], row["fieldname"]): row for row in stored.get("fields", ())}
	live_fields = {(row["dt"], row["fieldname"]): row for row in live["fields"]}
	fields = []
	for key in sorted(set(old_fields) | set(live_fields)):
		old, row = old_fields.get(key), live_fields.get(key)
		if row is None:
			if key in written:
				fields.append(old)
			continue
		merged = dict(row)
		for name in sorted(set(row) - {"dt", "fieldname"}):
			setting = row.get(name)
			if old is not None and str(setting) in written.get(key, {}).get(name, ()):
				merged[name] = old.get(name)
			elif old is None or not same_setting(setting, old.get(name)):
				changes.append(
					{
						"doctype": key[0],
						"fieldname": key[1],
						"setting": name,
						"snapshot": old and old.get(name),
						"live": setting,
					}
				)
		fields.append(merged)
	props = {(row["doctype"], row["fieldname"], row["property"]): row for row in stored.get("properties", ())}
	for row in live["properties"]:
		key = (row["doctype"], row["fieldname"], row["property"])
		if key not in props or not same_setting(props[key]["value"], row["value"]):
			changes.append(
				{
					"doctype": key[0],
					"fieldname": key[1],
					"setting": key[2],
					"snapshot": key in props and props[key]["value"],
					"live": row["value"],
				}
			)
		props[key] = row
	return {**stored, "fields": fields, "properties": [props[key] for key in sorted(props)]}, changes


class SiteUpgradeStore:
	"""Site folder storage of the snapshot and the upgrade history (`CustomizationUpgradePort`)."""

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
		"""Delete the snapshot of the active site after a successful restore."""
		self._snapshot_path().unlink(missing_ok=True)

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
