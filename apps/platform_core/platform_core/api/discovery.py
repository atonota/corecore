# SPDX-License-Identifier: MIT
"""HTTP entry points of the discovery engine (G-140). The rules are in `platform_core.shell.discovery_rules`.

Contract: `contracts/platform_core-discovery.openapi.yaml`.
Each user reads and changes only their own suggestions. The body never names a user.
"""

from typing import Any

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell.discovery import dismiss_suggestion as dismiss
from platform_core.shell.discovery import get_suggestions, read_activation_report
from platform_core.shell.http import require_session
from platform_core.shell.request_policy import BootstrapQuery, validate_query


class SuggestionsBody(BootstrapQuery):
	pass


class DismissBody(BootstrapQuery):
	rule_id: Any


class ReportQuery(BootstrapQuery):
	pass


# The service checks the session user's right on each task before it reads any data.
# POST because the answer counts the impression of each suggestion.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def list_suggestions() -> list[dict]:
	"""Return the next meaningful tasks for the current user, at most three, most important first."""
	user = require_session()
	frappe.get_doc("User", user).check_permission("read")
	validate_query(SuggestionsBody)
	return get_suggestions(user)


# The service writes only the session user's own state. Unknown keys such as `user` are rejected.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def dismiss_suggestion(rule_id: str = "") -> dict:
	"""Close one suggestion for the current user. It never returns."""
	user = require_session()
	frappe.get_doc("User", user).check_permission("read")
	validate_query(DismissBody)
	return dismiss(user, rule_id)


# `read_activation_report` starts with `frappe.only_for("System Manager")`.
@frappe.whitelist(methods=["GET"])
def get_activation_report() -> dict:
	"""Count users per rule: shown, dismissed and completed. Names no user. System Manager only."""
	require_session()
	if not frappe.has_permission("PLT Discovery State", "read"):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	validate_query(ReportQuery)
	return read_activation_report()
