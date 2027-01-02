# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoints that submit and cancel ERPNext Journal Entry records (CC-P679)."""

from __future__ import annotations

import frappe

from erpnext_bridge.journal import JOURNAL_ENTRY_DOCTYPE, ErpnextJournalService


@frappe.whitelist(methods=["POST"])
def submit_journal_entry(name: str) -> dict:
	"""Submit a balanced draft Journal Entry and return the checked General Ledger effect."""
	# The service checks the entry, its Company and GL Entry again on the record itself.
	if not frappe.has_permission(JOURNAL_ENTRY_DOCTYPE, "submit"):
		frappe.throw(frappe._("You do not have permission to submit journal entries."), frappe.PermissionError)
	return ErpnextJournalService(frappe_module=frappe).submit_journal_entry(name=name)


@frappe.whitelist(methods=["POST"])
def cancel_journal_entry(name: str) -> dict:
	"""Cancel a submitted Journal Entry and return the checked reverse General Ledger effect."""
	if not frappe.has_permission(JOURNAL_ENTRY_DOCTYPE, "cancel"):
		frappe.throw(frappe._("You do not have permission to cancel journal entries."), frappe.PermissionError)
	return ErpnextJournalService(frappe_module=frappe).cancel_journal_entry(name=name)
