# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint for the sales order reconciliation on ERPNext sites (CC-P752)."""

from __future__ import annotations

import frappe

from erpnext_bridge.order_trace import OrderTraceService


@frappe.whitelist(methods=["GET"])
def reconcile_sales_order(sales_order: str) -> dict:
	"""Compare a sales order's deliveries, invoices, payments and returns with its GL and stock ledgers."""
	if not frappe.has_permission("GL Entry", "read"):
		frappe.throw(frappe._("You do not have permission to reconcile this sales order."), frappe.PermissionError)
	return OrderTraceService().reconcile(sales_order)
