# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoints for authorized company accounting reads on ERPNext sites (CC-P384)."""

from __future__ import annotations

import frappe

from erpnext_bridge.accounting import (
	COMPANY_DOCTYPE,
	PAYMENT_ENTRY_DOCTYPE,
	ErpnextAccountingService,
)
from erpnext_bridge.cash_flow import ErpnextCashFlowService


@frappe.whitelist(methods=["GET"])
def get_party_account_summary(
	company: str,
	party_kind: str,
	party: str,
	from_date: str | None = None,
	to_date: str | None = None,
	currency: str | None = None,
) -> dict:
	"""Read a customer or supplier current account summary directly from ERPNext built-in reports."""
	if not frappe.has_permission(COMPANY_DOCTYPE, "read"):
		frappe.throw(
			frappe._("You do not have permission to read company accounting summaries."),
			frappe.PermissionError,
		)
	return ErpnextAccountingService().get_party_account_summary(
		company=company,
		party_kind=party_kind,
		party=party,
		from_date=from_date,
		to_date=to_date,
		currency=currency,
	)


@frappe.whitelist(methods=["GET"])
def list_invoices(
	company: str,
	party_kind: str = "customer",
	party: str | None = None,
	from_date: str | None = None,
	to_date: str | None = None,
	currency: str | None = None,
	limit: int | str | None = None,
) -> dict:
	"""Read submitted Sales Invoice or Purchase Invoice summaries of an authorized company."""
	if not frappe.has_permission(COMPANY_DOCTYPE, "read"):
		frappe.throw(
			frappe._("You do not have permission to read company invoices."),
			frappe.PermissionError,
		)
	return ErpnextAccountingService().list_invoices(
		company=company,
		party_kind=party_kind,
		party=party,
		from_date=from_date,
		to_date=to_date,
		currency=currency,
		limit=limit,
	)


@frappe.whitelist(methods=["GET"])
def list_payments(
	company: str,
	party_kind: str | None = None,
	party: str | None = None,
	from_date: str | None = None,
	to_date: str | None = None,
	currency: str | None = None,
	limit: int | str | None = None,
) -> dict:
	"""Read submitted Payment Entry summaries of an authorized company."""
	if not frappe.has_permission(PAYMENT_ENTRY_DOCTYPE, "read"):
		frappe.throw(
			frappe._("You do not have permission to read company payments."),
			frappe.PermissionError,
		)
	return ErpnextAccountingService().list_payments(
		company=company,
		party_kind=party_kind,
		party=party,
		from_date=from_date,
		to_date=to_date,
		currency=currency,
		limit=limit,
	)


@frappe.whitelist(methods=["GET"])
def get_cash_flow(
	company: str,
	from_date: str | None = None,
	to_date: str | None = None,
	periodicity: str | None = None,
	forecast_to_date: str | None = None,
) -> dict:
	"""Read realized cash per period from ERPNext's Cash Flow report and open due dates as forecast."""
	if not frappe.has_permission(COMPANY_DOCTYPE, "read"):
		frappe.throw(
			frappe._("You do not have permission to read company accounting summaries."),
			frappe.PermissionError,
		)
	return ErpnextCashFlowService().get_cash_flow(
		company=company,
		from_date=from_date,
		to_date=to_date,
		periodicity=periodicity,
		forecast_to_date=forecast_to_date,
	)
