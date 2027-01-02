# SPDX-License-Identifier: MIT
"""Whitelisted endpoints for Sales Order delivery and Shipment tracking (CC-P699)."""

from __future__ import annotations

import frappe
from frappe import _

from erpnext_bridge.fulfillment import SALES_ORDER_DOCTYPE, SHIPMENT_DOCTYPE, FulfillmentService


def _require_signed_in_caller() -> None:
	if getattr(frappe.session, "user", "Guest") in ("", "Guest"):
		raise frappe.PermissionError


@frappe.whitelist(methods=["GET"])
def get_sales_order_fulfillment(sales_order: str) -> dict:
	"""Read delivered, returned and open quantity of a Sales Order and its linked shipments."""
	_require_signed_in_caller()
	if not frappe.has_permission(SALES_ORDER_DOCTYPE, "read"):
		frappe.throw(_("You do not have permission to use this record."), frappe.PermissionError)
	return FulfillmentService(frappe_module=frappe).sales_order_fulfillment(sales_order)


@frappe.whitelist(methods=["POST"])
def record_shipment_tracking(shipment: str, tracking_status: str) -> dict:
	"""Record a carrier tracking status on a Shipment without changing any delivered quantity."""
	_require_signed_in_caller()
	if not frappe.has_permission(SHIPMENT_DOCTYPE, "write"):
		frappe.throw(_("You do not have permission to use this record."), frappe.PermissionError)
	return FulfillmentService(frappe_module=frappe).record_shipment_tracking(shipment, tracking_status)
