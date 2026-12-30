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
