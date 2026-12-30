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

	def restore_field_setters(self, doctype: str, fieldname: str, setters: dict) -> None:
		"""Write back the type, options and length setters of one field."""
		self.live_setters.setdefault((doctype, fieldname), {}).update(setters)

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
