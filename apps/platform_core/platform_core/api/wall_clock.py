# SPDX-License-Identifier: MIT
"""HTTP entry point for the recalculation of future wall-time events (CC-P260)."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell.http import require_session
from platform_core.wall_clock_events import recalculate


# CC-P260: frappe.only_for limits this to the System Manager. The default mode writes nothing.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def recalculate_wall_clock_events(apply: bool | int | str = 0) -> dict:
	"""Calculate future wall-time events again under the server TZDB. Preview unless apply is 1."""
	require_session()
	return recalculate(apply)
