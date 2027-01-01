# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint for team occupancy verification on ERPNext sites (CC-P443)."""

from __future__ import annotations

import frappe

from erpnext_bridge.occupancy import COMPANY_DOCTYPE, TeamOccupancyService


@frappe.whitelist(methods=["GET"])
def verify_team_occupancy(
	company: str, from_date: str, to_date: str, employee: str | None = None, project: str | None = None
) -> dict:
	"""Verify team occupancy from ERPNext tasks, timesheets and country work calendars."""
	if not frappe.has_permission(COMPANY_DOCTYPE, "read"):
		frappe.throw(frappe._("You do not have permission to verify team occupancy."), frappe.PermissionError)
	return TeamOccupancyService().verify_team_occupancy(
		company=company, from_date=from_date, to_date=to_date, employee=employee, project=project
	)
