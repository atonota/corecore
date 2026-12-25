# SPDX-License-Identifier: AGPL-3.0
"""CC-45: HTTP method for the retention cleanup of one company."""

import frappe
from frappe import _
from frappe.utils import now_datetime

from press_tr.press_identity.retention import OPERATOR_ROLE, FrappeRetentionStore, RetentionCleanup


@frappe.whitelist(methods=["POST"])
def purge_expired_records(team: str) -> dict:
	"""Remove one company's approved records whose retention ended. Held and pending records stay."""
	frappe.only_for(OPERATOR_ROLE)
	if not isinstance(team, str) or not team:
		frappe.throw(_("Choose the company whose records you want to clean.", context="press_tr"))
	# The server checks the user's right on this company before it reads any record.
	frappe.get_doc("Team", team).check_permission("write")
	removed = RetentionCleanup(FrappeRetentionStore(frappe), now_datetime()).run(team)
	return {"team": team, "removed": removed}
