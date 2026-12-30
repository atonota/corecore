# SPDX-License-Identifier: MIT
"""HTTP entry point for the recalculation of future wall-time events (CC-P260)."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell.http import require_session
from platform_core.wall_clock_events import EVENT_DOCTYPE, recalculate


# CC-P260: the preview shows every event of the site and apply rewrites them, so both need write
# permission on the events. `recalculate` also limits the work to the System Manager.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def recalculate_wall_clock_events(apply: bool | int | str = 0) -> dict:
	"""Calculate future wall-time events again under the server TZDB. Preview unless apply is 1."""
	require_session()
	if not frappe.has_permission(EVENT_DOCTYPE, "write"):
		frappe.throw(
			frappe._("You may not recalculate wall-time events.", context="platform_core.wall_clock"),
			frappe.PermissionError,
		)
	return recalculate(apply)
