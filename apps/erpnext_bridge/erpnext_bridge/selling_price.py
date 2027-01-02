# SPDX-License-Identifier: MIT
"""Selling price of one item through ERPNext Price List and Pricing Rule (CC-P701).

An unsaved Quotation runs the same `set_missing_values` and `calculate_taxes_and_totals` steps that
a saved quotation runs, so the reply holds the quotation's own rate and amount. Nothing is written.
ERPNext applies a rule's validity window only when the transaction date is set, and a blank company
admits only rules without a company. So both values are always passed.
"""

from __future__ import annotations

from datetime import date

from platform_core.sdk.business_documents import (
	BusinessBackendUnavailableError,
	BusinessDocumentRequestError,
	_date,
	_decimal,
	_text,
)

QUOTATION = "Quotation"
ERPNEXT = "erpnext"


def _plain(number: object) -> str:
	text = f"{number:f}" if hasattr(number, "is_finite") else repr(float(number))
	return text.rstrip("0").rstrip(".") if "." in text else text


class SellingPriceService:
	"""Price one item for a customer, company, quantity, price list and date with ERPNext."""

	def __init__(self, frappe_module=None):
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module

	def get_selling_price(
		self, company: str, customer: str, item_code: str, qty: object, price_list: str,
		transaction_date: str | None = None,
	) -> dict:
		frappe = self._frappe
		raw = {"company": company, "customer": customer, "item_code": item_code, "price_list": price_list}
		try:
			values = {name: _text(raw, name, required=True) for name in raw}
			amount = _decimal(qty, "qty", positive=True)
			day = _date(transaction_date, "transaction_date") if transaction_date else date.today().isoformat()
		except BusinessDocumentRequestError as error:
			frappe.throw(str(error))
		if ERPNEXT not in (frappe.get_installed_apps() or []):
			raise BusinessBackendUnavailableError(frappe._("ERPNext is not installed on this site."))
		frappe.has_permission(QUOTATION, "create", throw=True)
		frappe.has_permission("Company", "read", doc=values["company"], throw=True)
		frappe.has_permission("Customer", "read", doc=values["customer"], throw=True)
		quotation = frappe.new_doc(QUOTATION)
		quotation.update({
			"quotation_to": "Customer", "party_name": values["customer"], "company": values["company"],
			"transaction_date": day, "selling_price_list": values["price_list"],
			"items": [{"item_code": values["item_code"], "qty": float(amount)}],
		})
		quotation.set_missing_values()
		quotation.calculate_taxes_and_totals()
		row = quotation.items[0]
		rules = [name for name in (row.pricing_rules or "").replace("\n", ",").split(",") if name.strip()]
		return {
			"company": values["company"], "customer": values["customer"], "item_code": values["item_code"],
			"qty": amount, "price_list": values["price_list"], "transaction_date": day,
			"price_list_rate": _plain(row.price_list_rate), "rate": _plain(row.rate),
			"amount": _plain(row.amount), "pricing_rules": [name.strip() for name in rules],
		}

