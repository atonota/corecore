# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint for Workstation production capacity verification (CC-P687)."""

from __future__ import annotations

import frappe

from erpnext_bridge.capacity import WORK_ORDER_DOCTYPE, WorkstationCapacityService


@frappe.whitelist(methods=["GET"])
def verify_workstation_capacity(
	company: str, workstation: str, from_date: str, to_date: str, production_plan: str | None = None
) -> dict:
	"""Verify Work Order operations against the holidays, working hours and capacity of one Workstation."""
	if not frappe.has_permission(WORK_ORDER_DOCTYPE, "read"):
		frappe.throw(frappe._("You do not have permission to verify production capacity."), frappe.PermissionError)
	return WorkstationCapacityService().verify_workstation_capacity(
		company=company, workstation=workstation, from_date=from_date, to_date=to_date, production_plan=production_plan
	)
