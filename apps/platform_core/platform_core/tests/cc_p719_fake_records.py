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
