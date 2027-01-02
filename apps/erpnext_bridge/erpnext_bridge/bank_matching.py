# SPDX-License-Identifier: MIT
"""Match one Bank Transaction with one Payment Entry through ERPNext's Bank Reconciliation Tool (CC-P683).

ERPNext 16 finds candidates with `get_linked_payments` and links them with `reconcile_vouchers`.
Both functions check the caller's permissions. This adapter adds only three proven gaps:

- The tool's auto reconciliation links every candidate. Here several equal candidates stay open.
- The candidate query filters by the bank GL account, not by company. Here another company's bank
  account or payment never closes the transaction.
- `reconcile_vouchers` refuses a reconciled transaction. Here a repeated run returns the same result.
"""

from __future__ import annotations

import json
from decimal import Decimal

from platform_core.sdk.business_documents import PAYMENT

from erpnext_bridge.accounting import _clean_text, _resolve_period
from erpnext_bridge.gateway import ErpnextDocumentGateway

BANK_TRANSACTION_DOCTYPE = "Bank Transaction"
BANK_ACCOUNT_DOCTYPE = "Bank Account"
PAYMENT_ENTRY_DOCTYPE = "Payment Entry"
TOOL_MODULE = "erpnext.accounts.doctype.bank_reconciliation_tool.bank_reconciliation_tool"


class ErpnextReconciliationTool:
	"""Port to the whitelisted Bank Reconciliation Tool functions of the installed ERPNext."""

	def __init__(self, frappe_module) -> None:
		self._frappe = frappe_module

	def linked_payments(self, bank_transaction: str, period: dict[str, str]) -> list:
		"""Return Payment Entry candidates whose amount equals the unallocated amount."""
		find = self._frappe.get_attr(f"{TOOL_MODULE}.get_linked_payments")
		return find(
			bank_transaction, ["payment_entry", "exact_match"], period["from_date"], period["to_date"]
		)

	def reconcile(self, bank_transaction: str, payment_entry: str, amount: object) -> None:
		"""Link the payment with ERPNext's own allocation, clearance and status update."""
		voucher = {"payment_doctype": PAYMENT_ENTRY_DOCTYPE, "payment_name": payment_entry, "amount": amount}
		self._frappe.get_attr(f"{TOOL_MODULE}.reconcile_vouchers")(bank_transaction, json.dumps([voucher]))


class BankTransactionMatcher:
	"""Close a Bank Transaction only when exactly one Payment Entry of the same company matches."""

	def __init__(self, frappe_module=None, tool: ErpnextReconciliationTool | None = None) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._tool = tool or ErpnextReconciliationTool(frappe_module)

	def load(self, name: str):
		"""Read the transaction after the caller's write permission check."""
		frappe = self._frappe
		refusal = frappe._("You do not have permission to reconcile this bank transaction.")
		try:
			transaction = frappe.get_doc(BANK_TRANSACTION_DOCTYPE, name)
		except frappe.DoesNotExistError as missing:
			raise frappe.PermissionError(refusal) from missing
		if not frappe.has_permission(BANK_TRANSACTION_DOCTYPE, "write", doc=transaction, throw=False):
			raise frappe.PermissionError(refusal)
		return transaction

	def match(
		self, *, bank_transaction: str, from_date: str | None = None, to_date: str | None = None
	) -> dict:
		"""Match the transaction with Payment Entries posted in the period."""
		ErpnextDocumentGateway(frappe_module=self._frappe).require_erpnext(PAYMENT)
		name = _clean_text(bank_transaction, "bank_transaction")
		period = _resolve_period(from_date, to_date)
		transaction = self.load(name)
		linked = [
			row.payment_entry
			for row in transaction.get("payment_entries") or []
			if row.payment_document == PAYMENT_ENTRY_DOCTYPE
		]
		if Decimal(str(transaction.get("unallocated_amount") or 0)) <= 0:
			return self.describe(
				transaction, "matched" if len(linked) == 1 else "reconciled", linked, replayed=True
			)

		company = transaction.get("company")
		get_value = self._frappe.db.get_value
		if get_value(BANK_ACCOUNT_DOCTYPE, transaction.get("bank_account"), "company") != company:
			return self.describe(transaction, "foreign_company", [])
		unallocated = Decimal(str(transaction.get("unallocated_amount")))
		candidates = [
			row
			for row in self._tool.linked_payments(name, period)
			if row.get("doctype") == PAYMENT_ENTRY_DOCTYPE
			and Decimal(str(row.get("paid_amount"))) == unallocated
		]
		own = [
			row for row in candidates if get_value(PAYMENT_ENTRY_DOCTYPE, row["name"], "company") == company
		]
		if len(own) != 1:
			outcome = "ambiguous" if own else ("foreign_company" if candidates else "no_match")
			return self.describe(transaction, outcome, [row["name"] for row in own])
		self._tool.reconcile(name, own[0]["name"], own[0]["paid_amount"])
		return self.describe(self.load(name), "matched", [own[0]["name"]])

	def describe(self, transaction, outcome: str, payment_entries: list, replayed: bool = False) -> dict:
		"""Describe the outcome. Only `matched` names the linked Payment Entry."""
		return {
			"bank_transaction": transaction.name,
			"company": transaction.get("company"),
			"outcome": outcome,
			"payment_entry": payment_entries[0] if outcome == "matched" else None,
			"candidates": payment_entries if outcome == "ambiguous" else [],
			"status": transaction.get("status"),
			"replayed": replayed,
		}
