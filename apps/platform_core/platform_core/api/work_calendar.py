# SPDX-License-Identifier: MIT
"""Work calendar import endpoint (CC-P261). Contract: `contracts/platform_core-work-calendar.openapi.yaml`.

The bench command `import-work-calendar` does the same import. Both only run when a person starts
them. The holiday data comes from the site's `HolidaySource`. The rules are in
`platform_core.sdk.work_calendar`.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.sdk import work_calendar


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=600, user_based=True, ip_based=False, methods=["POST"])
def import_work_calendar(country: object = None, year: object = None) -> dict:
	"""Import the work calendar of one country and year from the site's holiday source.

	The caller needs the create and write permissions on "PLT Work Calendar". An existing record of
	the same country and year gets the new work week and exception days.
	"""
	for permission in ("create", "write"):
		if not frappe.has_permission(work_calendar.DOCTYPE, permission):
			frappe.throw(_("No permission to import work calendars."), frappe.PermissionError)
	if not isinstance(country, str) or not country.strip() or not frappe.db.exists("Country", country):
		frappe.throw(_("Select a valid country."))
	try:
		parsed_year = int(year) if isinstance(year, (int, str)) and not isinstance(year, bool) else None
	except ValueError:
		parsed_year = None
	if parsed_year is None:
		frappe.throw(_("Enter the year as a whole number."))
	try:
		return work_calendar.import_calendar(country, parsed_year)
	except work_calendar.MissingWorkCalendarError:
		frappe.throw(_("The holiday source has no calendar for this country and year."))
	except work_calendar.WorkCalendarError as error:
		frappe.throw(_(str(error)))
