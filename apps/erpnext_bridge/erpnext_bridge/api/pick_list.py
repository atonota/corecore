# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoints for Pick List serial and batch traces on ERPNext sites (CC-P698)."""

from __future__ import annotations

import frappe

from erpnext_bridge.pick_list import PICK_LIST_DOCTYPE, ErpnextPickListService


@frappe.whitelist(methods=["GET"])
def get_pick_list_trace(pick_list: str) -> dict:
	"""Read an ERPNext Pick List mapped to real Warehouse, Batch and Serial No records."""
	if not frappe.has_permission(PICK_LIST_DOCTYPE, "read"):
		frappe.throw(frappe._("You do not have permission to read pick lists."), frappe.PermissionError)
	return ErpnextPickListService(frappe_module=frappe).get_pick_list_trace(pick_list=pick_list)


@frappe.whitelist(methods=["POST"])
def complete_pick_list(pick_list: str, expected_version: str) -> dict:
	"""Complete a draft ERPNext Pick List after verifying that every serial belongs to its row warehouse."""
	if not frappe.has_permission(PICK_LIST_DOCTYPE, "submit"):
		frappe.throw(frappe._("You do not have permission to complete pick lists."), frappe.PermissionError)
	return ErpnextPickListService(frappe_module=frappe).complete_pick_list(
		pick_list=pick_list,
		expected_version=expected_version,
	)
