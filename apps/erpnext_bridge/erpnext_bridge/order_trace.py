# SPDX-License-Identifier: MIT
"""CC-P752: reconcile one sales order with its deliveries, invoices, payments and returns.

ERPNext stays the single owner of every number. This module reads submitted records through
`frappe.get_list`, so the caller's permissions apply, and writes nothing. It follows the document
links ERPNext stores (`against_sales_order`, `sales_order`, `reference_name`) and checks that
every voucher's GL Entry rows balance, that the customer's ledger balance matches the documents,
and that no event left a second payment or a second stock movement.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

SALES_ORDER = "Sales Order"
GL_ENTRY = "GL Entry"
STOCK_LEDGER_ENTRY = "Stock Ledger Entry"
CENT = Decimal("0.01")
LINKS = (
	("Delivery Note", "Delivery Note Item", "against_sales_order"),
	("Sales Invoice", "Sales Invoice Item", "sales_order"),
)
DOCUMENT_FIELDS = ["name", "is_return", "return_against", "grand_total", "update_stock"]
PAYMENT_FIELDS = ["name", "payment_type", "paid_amount"]
GL_FIELDS = ["voucher_no", "party", "debit", "credit", "against_voucher"]
STOCK_FIELDS = ["voucher_no", "voucher_detail_no", "actual_qty"]


def _amount(raw: object) -> Decimal:
	return Decimal(str(raw or 0)).quantize(CENT)


class FrappeOrderTraceReader:
	"""Read submitted ERPNext records with the caller's permissions."""

	def __init__(self, frappe_module=None):
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module

	def sales_order(self, name: str):
		frappe = self._frappe
		refusal = frappe._("You do not have permission to reconcile this sales order.")
		try:
			order = frappe.get_doc(SALES_ORDER, name)
		except frappe.DoesNotExistError as missing:
			raise frappe.PermissionError(refusal) from missing
		if not frappe.has_permission(SALES_ORDER, "read", doc=order) or not frappe.has_permission(GL_ENTRY, "read"):
			raise frappe.PermissionError(refusal)
		return order

	def linked(
		self, doctype: str, child: str, field: str, names: list[str], fields: list[str], statuses=(1,)
	) -> list[dict]:
		if not names:
			return []
		filters = [[child, field, "in", names], [doctype, "docstatus", "in", list(statuses)]]
		return self._frappe.get_list(doctype, filters=filters, fields=fields, distinct=True, limit_page_length=0)

	def ledger(self, doctype: str, vouchers: list[str], fields: list[str]) -> list[dict]:
		if not vouchers:
			return []
		filters = {"voucher_no": ["in", vouchers], "is_cancelled": 0}
		return self._frappe.get_list(doctype, filters=filters, fields=fields, limit_page_length=0)


class OrderTraceService:
	"""Compare one sales order's document trace with its GL, stock and customer ledgers."""

	def __init__(self, reader: FrappeOrderTraceReader | None = None):
		self._reader = reader or FrappeOrderTraceReader()

	def reconcile(self, sales_order: str) -> dict:
		reader = self._reader
		order = reader.sales_order(sales_order)
		documents, issues = [], []
		for doctype, child, field in LINKS:
			for row in reader.linked(doctype, child, field, [order.name], [*DOCUMENT_FIELDS, "docstatus"], (1, 2)):
				documents.append({"doctype": doctype, **row})
		# A payment may still point at an invoice cancelled after it, so cancelled invoices are searched too.
		every_invoice = [row["name"] for row in documents if row["doctype"] == "Sales Invoice"]
		documents = [row for row in documents if row["docstatus"] == 1]
		invoices = [row["name"] for row in documents if row["doctype"] == "Sales Invoice"]
		payments = reader.linked(
			"Payment Entry", "Payment Entry Reference", "reference_name", [order.name, *every_invoice], PAYMENT_FIELDS
		)
		documents += [{"doctype": "Payment Entry", **row} for row in payments]
		vouchers = [row["name"] for row in documents]
		gl_rows = reader.ledger(GL_ENTRY, vouchers, GL_FIELDS)
		for voucher in vouchers:
			rows = [row for row in gl_rows if row["voucher_no"] == voucher]
			if sum(_amount(row["debit"]) for row in rows) != sum(_amount(row["credit"]) for row in rows):
				issues.append({"code": "unbalanced_voucher", "voucher": voucher})
		party_rows = [row for row in gl_rows if row.get("party") == order.customer]
		for row in party_rows:
			if (row.get("against_voucher") or row["voucher_no"]) not in [order.name, *vouchers]:
				issues.append({"code": "unlinked_ledger_row", "voucher": row["voucher_no"]})
		invoiced = sum((_amount(row["grand_total"]) for row in documents if row["name"] in invoices), Decimal(0))
		paid = sum(
			(_amount(row["paid_amount"]) * (1 if row["payment_type"] == "Receive" else -1) for row in payments),
			Decimal(0),
		)
		ledger_balance = sum((_amount(row["debit"]) - _amount(row["credit"]) for row in party_rows), Decimal(0))
		if payments and paid > (invoiced if invoices else _amount(order.grand_total)):
			issues.append({"code": "duplicate_payment", "voucher": payments[-1]["name"]})
		if ledger_balance != invoiced - paid:
			issues.append({"code": "party_balance_mismatch", "voucher": order.name})
		stock_vouchers = [
			row["name"] for row in documents if row["doctype"] == "Delivery Note" or row.get("update_stock")
		]
		stock_rows = reader.ledger(STOCK_LEDGER_ENTRY, stock_vouchers, STOCK_FIELDS)
		for (voucher, _detail), count in Counter(
			(row["voucher_no"], row["voucher_detail_no"]) for row in stock_rows
		).items():
			if count > 1:
				issues.append({"code": "duplicate_stock_movement", "voucher": voucher})
		delivered = -sum((Decimal(str(row["actual_qty"])) for row in stock_rows), Decimal(0))
		if delivered > Decimal(str(order.total_qty)):
			issues.append({"code": "over_delivery", "voucher": order.name})
		return {
			"sales_order": order.name,
			"company": order.company,
			"customer": order.customer,
			"currency": order.currency,
			"documents": [{key: row.get(key) for key in ("doctype", "name", "return_against")} for row in documents],
			"party_balance": {"ledger": str(ledger_balance), "documents": str(invoiced - paid)},
			"stock": {"ordered": str(order.total_qty), "delivered": str(delivered)},
			"issues": issues,
			"matched": not issues,
		}
