# SPDX-License-Identifier: MIT
"""Ended membership anonymization endpoint (CC-P348).

Contract: `contracts/platform_core-membership-retention.openapi.yaml`. The bench command
`anonymize-ended-memberships` does the same cleanup. Both only run when a person starts them.
The rules are in `platform_core.identity.membership_retention`.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.identity import membership_retention


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=600, user_based=True, ip_based=False, methods=["POST"])
def anonymize_ended_memberships() -> dict:
	"""Anonymize the ended memberships whose retention period is over. Members under legal hold stay.

	The caller needs the System Manager role and the read permission on the membership record. No role
	has the write permission, because only identity-sync edits the record (CC-P346).
	"""
	frappe.only_for("System Manager")
	if not frappe.has_permission(membership_retention.MEMBERSHIP_DOCTYPE, "read"):
		frappe.throw(_("No permission to anonymize memberships."), frappe.PermissionError)
	return membership_retention.anonymize_expired_memberships()
