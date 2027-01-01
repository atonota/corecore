# SPDX-License-Identifier: MIT
"""Site configuration: employee_monitoring.locations maps User IDs to work locations.

employee_monitoring.rules maps those locations to on, anonymized or off.
Only the site supplies these mappings. Missing or invalid settings disable collection.
"""

import hmac
import json
from collections.abc import Callable

FEATURES = frozenset({"calls_per_user", "team_occupancy"})


class EmployeeMonitoring:
	def __init__(self, settings: object, site: str, key: Callable[[], str]):
		config = settings if isinstance(settings, dict) else {}
		locations = config.get("locations")
		rules = config.get("rules")
		self.locations = locations if isinstance(locations, dict) else {}
		self.rules = rules if isinstance(rules, dict) else {}
		self.site = site
		self.key = key

	def counter(self, user: str, feature: str = "calls_per_user") -> tuple[str, str] | None:
		location = self.locations.get(user)
		if feature not in FEATURES or not isinstance(location, str) or not location.strip():
			return None
		mode = self.rules.get(location)
		if mode not in ("on", "anonymized"):
			return None
		# Separate histories so a later switch to on cannot identify anonymous activity.
		scope = json.dumps([self.site, feature, location, mode, user]).encode()
		name = hmac.digest(self.key().encode(), scope, "sha256").hex()
		return name, user if mode == "on" else f"user-{name[:24]}"
