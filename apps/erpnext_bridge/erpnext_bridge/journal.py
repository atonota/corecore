# SPDX-License-Identifier: MIT
"""Submit and cancel ERPNext Journal Entry records and prove their General Ledger effect (CC-P679).

ERPNext 16 owns the ledger. `JournalEntry.validate_total_debit_and_credit` refuses an unbalanced
entry, `on_submit` posts GL Entry rows and `on_cancel` posts reverse rows through
`general_ledger.make_reverse_gl_entries`. This service only calls `submit()` and `cancel()` and
then reads the GL Entry rows of the voucher. It never writes a GL Entry row itself.

The bridge refuses an unbalanced entry before ERPNext runs, so the ledger stays untouched. After the
call it compares the ledger with the entry. A mismatch raises an error, so Frappe rolls back the
request and no half-posted voucher stays.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from platform_core.sdk.business_documents import BusinessDocumentRequestError

from erpnext_bridge.gateway import ErpnextDocumentGateway

JOURNAL_ENTRY_DOCTYPE = "Journal Entry"
GL_ENTRY_DOCTYPE = "GL Entry"
COMPANY_DOCTYPE = "Company"
CENT = Decimal("0.01")


class LedgerMismatchError(BusinessDocumentRequestError):
	"""The GL Entry rows of a voucher do not match its Journal Entry lines."""


def _amount(raw: object) -> Decimal:
	return Decimal(str(raw or 0)).quantize(CENT)


def _net_by_account(rows) -> dict[str, Decimal]:
	totals: dict[str, Decimal] = defaultdict(Decimal)
	for row in rows:
		totals[row.get("account")] += _amount(row.get("debit")) - _amount(row.get("credit"))
	return {account: net for account, net in totals.items() if net}


class ErpnextJournalService:
	"""Submit or cancel one Journal Entry through ERPNext and check the General Ledger afterwards."""

	def __init__(self, frappe_module=None, gateway: ErpnextDocumentGateway | None = None) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)

	def open_entry(self, name: object, action: str):
		"""Load the entry after the session, document and company permission checks for `action`."""
		frappe = self._frappe
		self._gateway.require_erpnext(JOURNAL_ENTRY_DOCTYPE)
		session_user = getattr(getattr(frappe, "session", None), "user", None)
		if not isinstance(session_user, str) or session_user in ("", "Guest"):
			raise frappe.PermissionError(frappe._("Sign in to change journal entries."))
		if not isinstance(name, str) or not name.strip():
			raise BusinessDocumentRequestError(frappe._("The name field must be a Journal Entry name."))
		entry = frappe.get_doc(JOURNAL_ENTRY_DOCTYPE, name.strip())
		frappe.has_permission(JOURNAL_ENTRY_DOCTYPE, action, doc=entry, throw=True)
		frappe.has_permission(COMPANY_DOCTYPE, "read", doc=entry.company, throw=True)
		frappe.has_permission(GL_ENTRY_DOCTYPE, "read", throw=True)
		return entry

	def ledger_rows(self, entry, *, active_only: bool) -> list:
		"""Read the GL Entry rows of the voucher with the caller's permissions."""
		filters = {"voucher_type": JOURNAL_ENTRY_DOCTYPE, "voucher_no": entry.name, "company": entry.company}
		if active_only:
			filters["is_cancelled"] = 0
		return self._frappe.get_list(
			GL_ENTRY_DOCTYPE, filters=filters, fields=["account", "debit", "credit", "is_cancelled"]
		)

	def summary(self, entry, rows: list, net: dict[str, Decimal]) -> dict:
		return {
			"doctype": JOURNAL_ENTRY_DOCTYPE,
			"name": entry.name,
			"company": entry.company,
			"docstatus": int(entry.get("docstatus") or 0),
			"ledger_rows": len(rows),
			"ledger_net_by_account": {account: str(net_amount) for account, net_amount in sorted(net.items())},
		}

	def submit_journal_entry(self, *, name: str) -> dict:
		"""CC-P679-A/B: submit a balanced draft entry and prove the GL rows equal its lines."""
		frappe = self._frappe
		entry = self.open_entry(name, "submit")
		if int(entry.get("docstatus") or 0) != 0:
			raise BusinessDocumentRequestError(frappe._("Only a draft Journal Entry can be submitted."))
		lines = entry.get("accounts") or []
		debit = sum((_amount(line.get("debit")) for line in lines), Decimal())
		credit = sum((_amount(line.get("credit")) for line in lines), Decimal())
		if not lines or debit != credit:
			raise BusinessDocumentRequestError(
				frappe._("Total Debit must be equal to Total Credit. The difference is {0}").format(
					debit - credit
				)
			)
		entry.submit()
		rows = self.ledger_rows(entry, active_only=True)
		posted = _net_by_account(rows)
		if posted != _net_by_account(lines):
			raise LedgerMismatchError(frappe._("General Ledger rows do not match the Journal Entry."))
		return self.summary(entry, rows, posted)

	def cancel_journal_entry(self, *, name: str) -> dict:
		"""CC-P679-A: cancel a submitted entry and prove the reverse GL rows cancel every account."""
		frappe = self._frappe
		entry = self.open_entry(name, "cancel")
		if int(entry.get("docstatus") or 0) != 1:
			raise BusinessDocumentRequestError(frappe._("Only a submitted Journal Entry can be cancelled."))
		entry.cancel()
		rows = self.ledger_rows(entry, active_only=False)
		remaining = _net_by_account(rows)
		if not rows or remaining:
			raise LedgerMismatchError(frappe._("General Ledger rows were not reversed on cancel."))
		return self.summary(entry, rows, remaining)
