# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint for ERPNext selling prices (CC-P701)."""

from __future__ import annotations

import frappe

from erpnext_bridge.selling_price import SellingPriceService


@frappe.whitelist(methods=["GET"])
def get_selling_price(
	company: str, customer: str, item_code: str, qty: str, price_list: str, transaction_date: str | None = None
) -> dict:
	"""Return the quotation rate and amount of one item after ERPNext Price List and Pricing Rule."""
	if not frappe.has_permission("Quotation", "create"):
		frappe.throw(frappe._("You do not have permission to price a quotation."), frappe.PermissionError)
	return SellingPriceService(frappe_module=frappe).get_selling_price(
		company=company, customer=customer, item_code=item_code, qty=qty, price_list=price_list,
		transaction_date=transaction_date,
	)
