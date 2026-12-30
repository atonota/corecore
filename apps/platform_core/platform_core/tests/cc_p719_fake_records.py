# SPDX-License-Identifier: MIT
"""CC-P719: app versions and upgrade history of the in-memory customization port."""

from __future__ import annotations

import copy


class FakeUpgradeRecords:
	"""Mixin of `FakeCustomizationUpgradePort`: the code versions and the finished upgrades."""

	def app_versions(self) -> dict[str, str]:
		"""Return the versions the running code migrates to; a test sets `target_versions`."""
		return dict(self.__dict__.get("target_versions", {"custom01": "1.1.0"}))

	def record_upgrade(self, entry: dict) -> None:
		"""Keep one finished upgrade in memory."""
		self.__dict__.setdefault("history", []).append(copy.deepcopy(entry))

	def adopted_fields(self) -> set[tuple[str, str]]:
		"""Return every field an earlier upgrade in memory adopted."""
		return {tuple(key) for entry in self.__dict__.get("history", []) for key in entry.get("adopted_fields", ())}

	def field_setter_rows(self, doctype: str, fieldname: str) -> list[dict]:
		"""Return every setter of one field: the type, options and length and the tenant settings."""
		shape = [{"property": prop, "value": setting} for prop, setting in self.live_setters.get((doctype, fieldname), {}).items()]
		return shape + [
			{"property": row["property"], "value": row["value"], "is_system_generated": row.get("is_system_generated", 0)}
			for row in self.stored_properties
			if (row["doctype"], row["fieldname"]) == (doctype, fieldname)
		]

	def restore_field_setters(self, doctype: str, fieldname: str, rows: list[dict]) -> list[dict]:
		"""Write back every setter of one field; nothing fails in memory."""
		for row in rows:
			if row["property"] in ("fieldtype", "options", "length"):
				self.live_setters.setdefault((doctype, fieldname), {})[row["property"]] = row["value"]
			else:
				self.stored_properties.append({"doctype": doctype, "fieldname": fieldname, **row})
		return []

	def live_rows(self, field_keys: set, property_keys: set) -> dict:
		"""Return the live rows of the snapshot keys whatever their `is_system_generated` flag."""

		def plain(row: dict) -> dict:
			return {key: setting for key, setting in row.items() if key != "is_system_generated"}

		return {
			"fields": [
				plain(row) for row in self.stored_fields if (row["dt"], row["fieldname"]) in field_keys
			],
			"properties": [
				plain(row)
				for row in self.stored_properties
				if (row["doctype"], row["fieldname"], row["property"]) in property_keys
			],
		}
