# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint for partial Purchase Receipt recording on ERPNext sites (CC-P691)."""

from __future__ import annotations

import frappe

from erpnext_bridge.goods_receipt import PURCHASE_RECEIPT_DOCTYPE, record_partial_receipt_for_site


@frappe.whitelist(methods=["POST"])
def record_partial_purchase_receipt(
	purchase_order: str,
	warehouse: str,
	items: object,
	posting_date: str | None = None,
	supplier_delivery_note: str | None = None,
	operation_key: str | None = None,
) -> dict:
	"""Record at most one partial Purchase Receipt per operation key for delivered Purchase Order items."""
	session_user = getattr(getattr(frappe, "session", None), "user", None)
	if not isinstance(session_user, str) or session_user in ("", "Guest"):
		raise frappe.PermissionError
	if not frappe.has_permission(PURCHASE_RECEIPT_DOCTYPE, "create"):
		frappe.throw(
			frappe._("You do not have permission to record a purchase receipt."),
			frappe.PermissionError,
		)
	if not frappe.has_permission(PURCHASE_RECEIPT_DOCTYPE, "submit"):
		frappe.throw(
			frappe._("You do not have permission to record a purchase receipt."),
			frappe.PermissionError,
		)
	return record_partial_receipt_for_site(
		purchase_order=purchase_order,
		warehouse=warehouse,
		items=items,
		posting_date=posting_date,
		supplier_delivery_note=supplier_delivery_note,
		operation_key=operation_key,
		frappe_module=frappe,
	)
