# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint for permitted group company consolidation on ERPNext sites (CC-P677)."""

from __future__ import annotations

import frappe

from erpnext_bridge.accounting import COMPANY_DOCTYPE
from erpnext_bridge.consolidation import PROFIT_AND_LOSS, ErpnextConsolidationService


@frappe.whitelist(methods=["GET"])
def get_consolidated_financial_statement(
	company: str,
	from_date: str,
	to_date: str,
	statement: str = PROFIT_AND_LOSS,
	currency: str | None = None,
	require_complete_group: int | str | bool = False,
) -> dict:
	"""Read permitted group company totals from ERPNext Consolidated Financial Statement."""
	if not frappe.has_permission(COMPANY_DOCTYPE, "read"):
		frappe.throw(
			frappe._("You do not have permission to read consolidated group financial statements."),
			frappe.PermissionError,
		)
	return ErpnextConsolidationService().get_consolidated_financial_statement(
		company=company,
		from_date=from_date,
		to_date=to_date,
		statement=statement,
		currency=currency,
		require_complete_group=require_complete_group,
	)
