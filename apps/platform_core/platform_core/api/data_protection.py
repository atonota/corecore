# SPDX-License-Identifier: MIT
"""Public read endpoints of the data protection rules and the sub-processor list (CC-P338).

Contract: `contracts/platform_core-identity.openapi.yaml` and `contracts/data_protection.schema.json`.

The sign-up screen asks the rule of the chosen country before the account exists, and the legal
text pages are public. So both endpoints are open to guests. They return only the public rule and
the public list, never data of a person. Neither endpoint writes.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.privacy import data_protection


# Public data only: the law record of a country. No person data and no write.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60)
def country_rule(country: str | None = None) -> dict:
	"""The data protection rule of one country, with the warnings for the sign-up screen."""
	return data_protection.rule_for_country(country)


# Public data only: a published sub-processor list. No person data and no write.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60)
def subprocessors(list_version: str | None = None) -> dict:
	"""The current sub-processor list, or the asked older version, for the legal text pages."""
	registry = data_protection.subprocessors()
	if list_version in (None, ""):
		return registry.current()
	return registry.version(list_version)
