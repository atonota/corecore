# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint for reading ERPNext bills of materials (CC-P685)."""

from __future__ import annotations

import frappe

from erpnext_bridge.bom import BOM_DOCTYPE, ErpnextBomService


@frappe.whitelist(methods=["GET"])
def get_bill_of_materials(company: str, item_code: str, bom: str | None = None) -> dict:
	"""Read the active ERPNext BOM tree of an item with quantities and units."""
	if not frappe.has_permission(BOM_DOCTYPE, "read"):
		frappe.throw(frappe._("You do not have permission to read this bill of materials."), frappe.PermissionError)
	return ErpnextBomService().get_bill_of_materials(company=company, item_code=item_code, bom=bom)
