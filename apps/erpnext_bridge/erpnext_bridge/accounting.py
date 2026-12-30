# SPDX-License-Identifier: MIT
"""Authorized reading of company invoices, payments and party current account summaries (CC-P384).

Unlike `platform_core.api.invoices` (which downloads Corecore's own subscription invoices from
Press), this service reads the tenant company's own ERPNext 16 accounting records and party
current account summaries (`Accounts Receivable Summary` and `Accounts Payable Summary`).

Balances come verbatim from ERPNext's built-in reports through `frappe.desk.query_report.run`
without separate arithmetic. Every response carries the currency and period. Ledger entries are
never modified. Every unauthorized request is refused with `frappe.PermissionError` (HTTP 403)
before reading or returning any amount.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Protocol

from platform_core.sdk.business_documents import (
	CUSTOMER,
	MAX_TEXT,
	PAYMENT,
	PURCHASE_INVOICE,
	SALES_INVOICE,
	SUPPLIER,
	BusinessDocumentRequestError,
)

from erpnext_bridge.gateway import ErpnextDocumentGateway

COMPANY_DOCTYPE = "Company"
CUSTOMER_DOCTYPE = "Customer"
SUPPLIER_DOCTYPE = "Supplier"
SALES_INVOICE_DOCTYPE = "Sales Invoice"
PURCHASE_INVOICE_DOCTYPE = "Purchase Invoice"
PAYMENT_ENTRY_DOCTYPE = "Payment Entry"
REPORT_DOCTYPE = "Report"

RECEIVABLE_SUMMARY_REPORT = "Accounts Receivable Summary"
PAYABLE_SUMMARY_REPORT = "Accounts Payable Summary"

PARTY_SPECS: dict[str, dict[str, str]] = {
	CUSTOMER: {
		"party_doctype": CUSTOMER_DOCTYPE,
		"invoice_doctype": SALES_INVOICE_DOCTYPE,
		"invoice_kind": SALES_INVOICE,
		"party_field": "customer",
		"report_name": RECEIVABLE_SUMMARY_REPORT,
		"return_column": "credit_note",
		"direction": "receivable",
	},
	SUPPLIER: {
		"party_doctype": SUPPLIER_DOCTYPE,
		"invoice_doctype": PURCHASE_INVOICE_DOCTYPE,
		"invoice_kind": PURCHASE_INVOICE,
		"party_field": "supplier",
		"report_name": PAYABLE_SUMMARY_REPORT,
		"return_column": "debit_note",
		"direction": "payable",
	},
}

CURRENCY_CODE = re.compile(r"^[A-Z]{3}$")
DEFAULT_CURRENCY = "TRY"
DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 100


def _clean_text(raw: object, label: str, *, required: bool = True, limit: int = MAX_TEXT) -> str | None:
	if raw in (None, "") and not required:
		return None
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > limit:
		raise BusinessDocumentRequestError(f"The {label} field must be text of 1 to {limit} characters.")
	return raw.strip()


def _clean_date(raw: object, label: str, *, required: bool = True) -> str | None:
	if raw in (None, "") and not required:
		return None
	if not isinstance(raw, str):
		raise BusinessDocumentRequestError(f"The {label} field must be an ISO date such as 2026-12-31.")
	try:
		return date.fromisoformat(raw.strip()).isoformat()
	except ValueError as invalid:
		raise BusinessDocumentRequestError(
			f"The {label} field must be an ISO date such as 2026-12-31."
		) from invalid


def _clean_party_kind(raw: object, *, required: bool = True) -> str | None:
	if raw in (None, "") and not required:
		return None
	if not isinstance(raw, str) or raw.strip().lower() not in PARTY_SPECS:
		raise BusinessDocumentRequestError("The party_kind field must be customer or supplier.")
	return raw.strip().lower()


def _clean_currency(raw: object) -> str | None:
	if raw in (None, ""):
		return None
	if not isinstance(raw, str) or not CURRENCY_CODE.fullmatch(raw.strip().upper()):
		raise BusinessDocumentRequestError("The currency field must be a 3-letter ISO 4217 code.")
	return raw.strip().upper()


def _clean_limit(raw: object) -> int:
	if raw in (None, ""):
		return DEFAULT_PAGE_LIMIT
	if isinstance(raw, bool):
		raise BusinessDocumentRequestError(f"The limit field must be an integer between 1 and {MAX_PAGE_LIMIT}.")
	try:
		parsed = int(str(raw).strip())
	except ValueError as invalid:
		raise BusinessDocumentRequestError(
			f"The limit field must be an integer between 1 and {MAX_PAGE_LIMIT}."
		) from invalid
	if parsed < 1 or parsed > MAX_PAGE_LIMIT:
		raise BusinessDocumentRequestError(
			f"The limit field must be an integer between 1 and {MAX_PAGE_LIMIT}."
		)
	return parsed


def _resolve_period(from_date: object, to_date: object) -> dict[str, str]:
	resolved_end = _clean_date(to_date, "to_date", required=False) or date.today().isoformat()
	resolved_start = _clean_date(from_date, "from_date", required=False) or f"{resolved_end[:4]}-01-01"
	if resolved_start > resolved_end:
		raise BusinessDocumentRequestError("The from_date field cannot be later than to_date.")
	return {"from_date": resolved_start, "to_date": resolved_end}


def _currency_code(stored: object, fallback: object) -> str:
	return str(stored or fallback).strip().upper()


def _decimal_text(raw_amount: object) -> str:
	if raw_amount in (None, ""):
		return "0.00"
	if isinstance(raw_amount, bool) or not isinstance(raw_amount, str | int | float | Decimal):
		raise BusinessDocumentRequestError("Amount received from ERPNext is not a valid decimal number.")
	try:
		parsed = Decimal(str(raw_amount).strip())
	except InvalidOperation as invalid:
		raise BusinessDocumentRequestError(
			"Amount received from ERPNext is not a valid decimal number."
		) from invalid
	if not parsed.is_finite():
		raise BusinessDocumentRequestError("Amount received from ERPNext must be finite.")
	if parsed.as_tuple().exponent > -2:
		return str(parsed.quantize(Decimal("0.01")))
	return str(parsed)


def _column_fieldnames(columns: object) -> list[str]:
	if not isinstance(columns, list | tuple):
		return []
	names: list[str] = []
	for col in columns:
		if isinstance(col, Mapping) and isinstance(col.get("fieldname"), str):
			names.append(col["fieldname"])
		elif isinstance(col, str):
			names.append(col.split(":", 1)[0].strip())
		else:
			names.append("")
	return names


def _row_mapping(raw_row: object, fieldnames: list[str]) -> dict[str, object] | None:
	if isinstance(raw_row, Mapping):
		return dict(raw_row)
	if isinstance(raw_row, list | tuple) and fieldnames:
		return {
			field_name: raw_row[idx]
			for idx, field_name in enumerate(fieldnames)
			if field_name and idx < len(raw_row)
		}
	return None


class ErpnextReportRunner(Protocol):
	"""Collaborator protocol that executes a built-in ERPNext report through Frappe."""

	def run(self, report_name: str, filters: Mapping[str, object]) -> Mapping[str, object]:
		"""Execute `report_name` with `filters` and return Frappe's `columns` and `result` mapping."""
		...


class FrappeQueryReportRunner:
	"""Default report runner delegating to `frappe.desk.query_report.run` (`GuardedReport` path)."""

	def run(self, report_name: str, filters: Mapping[str, object]) -> Mapping[str, object]:
		"""Run `report_name` with `ignore_prepared_report=True` through Frappe's report engine."""
		from frappe.desk.query_report import run

		report_output = run(
			report_name=report_name,
			filters=dict(filters),
			ignore_prepared_report=True,
		)
		return report_output if isinstance(report_output, Mapping) else {}


class ErpnextAccountingService:
	"""Read ERPNext 16 company invoices, payments and party current account summaries."""

	def __init__(
		self,
		frappe_module=None,
		gateway: ErpnextDocumentGateway | None = None,
		report_runner: ErpnextReportRunner | None = None,
	) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)
		self._report_runner = report_runner or FrappeQueryReportRunner()

	def mark_private_response(self) -> None:
		"""Set no-store headers when running inside an HTTP request so financial summaries never cache."""
		local_ctx = getattr(self._frappe, "local", None)
		headers = getattr(local_ctx, "response_headers", None)
		if hasattr(headers, "update"):
			headers.update({"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

	def require_signed_in_user(self) -> str:
		"""Refuse unauthenticated or Guest sessions with 403 before touching any parameter or record."""
		frappe = self._frappe
		session_obj = getattr(frappe, "session", None)
		session_user = getattr(session_obj, "user", None)
		if not isinstance(session_user, str) or not session_user.strip() or session_user.strip() == "Guest":
			raise frappe.PermissionError(
				frappe._("You do not have permission to read company accounting summaries.")
			)
		return session_user.strip()

	def require_company_access(self, company_name: str):
		"""Verify `company_name` exists and the caller has read permission on that Company record."""
		frappe = self._frappe
		refusal = frappe._("You do not have permission to read accounting records of this company.")
		does_not_exist = getattr(frappe, "DoesNotExistError", LookupError)
		try:
			company_doc = frappe.get_doc(COMPANY_DOCTYPE, company_name)
		except does_not_exist as missing:
			raise frappe.PermissionError(refusal) from missing
		if not frappe.has_permission(COMPANY_DOCTYPE, "read", doc=company_doc, throw=False):
			raise frappe.PermissionError(refusal)
		return company_doc

	def require_party_access(self, party_doctype: str, party_name: str, company_name: str):
		"""Verify `party_name` exists, belongs to `company_name` when scoped, and is readable."""
		frappe = self._frappe
		refusal = frappe._("You do not have permission to read this party account.")
		does_not_exist = getattr(frappe, "DoesNotExistError", LookupError)
		try:
			party_doc = frappe.get_doc(party_doctype, party_name)
		except does_not_exist as missing:
			raise frappe.PermissionError(refusal) from missing
		party_company = party_doc.get("company") if hasattr(party_doc, "get") else None
		if isinstance(party_company, str) and party_company.strip() and party_company.strip() != company_name:
			raise frappe.PermissionError(refusal)
		if not frappe.has_permission(party_doctype, "read", doc=party_doc, throw=False):
			raise frappe.PermissionError(refusal)
		return party_doc

	def require_report_access(self, report_name: str, invoice_doctype: str) -> None:
		"""Verify read and report permissions on `invoice_doctype` and `Report.is_permitted()`."""
		frappe = self._frappe
		refusal = frappe._("You do not have permission to read this party account summary.")
		# CC-P387: the summary covers every invoice of the party, so a shared invoice is not enough.
		if not frappe.has_permission(invoice_doctype, "read", throw=False, ignore_share_permissions=True):
			raise frappe.PermissionError(refusal)
		if not frappe.has_permission(invoice_doctype, "report", throw=False):
			raise frappe.PermissionError(refusal)
		does_not_exist = getattr(frappe, "DoesNotExistError", LookupError)
		try:
			report_doc = frappe.get_doc(REPORT_DOCTYPE, report_name)
		except does_not_exist as missing:
			raise frappe.PermissionError(refusal) from missing
		permitted_check = getattr(report_doc, "is_permitted", None)
		if not callable(permitted_check) or not permitted_check():
			raise frappe.PermissionError(refusal)

	def get_party_account_summary(
		self,
		*,
		company: str,
		party_kind: str,
		party: str,
		from_date: str | None = None,
		to_date: str | None = None,
		currency: str | None = None,
	) -> dict:
		"""CC-P384-A/B: read a customer or supplier current account summary from ERPNext's report."""
		self.require_signed_in_user()
		normalized_kind = _clean_party_kind(party_kind)
		spec = PARTY_SPECS[normalized_kind]
		self._gateway.require_erpnext(spec["invoice_kind"])

		clean_company = _clean_text(company, "company")
		clean_party = _clean_text(party, "party")
		period = _resolve_period(from_date, to_date)
		requested_currency = _clean_currency(currency)

		company_doc = self.require_company_access(clean_company)
		party_doc = self.require_party_access(spec["party_doctype"], clean_party, clean_company)
		self.require_report_access(spec["report_name"], spec["invoice_doctype"])

		report_filters: dict[str, object] = {
			"company": clean_company,
			"report_date": period["to_date"],
			"from_date": period["from_date"],
			"to_date": period["to_date"],
			"party_type": spec["party_doctype"],
			"party": [clean_party],
			"ageing_based_on": "Due Date",
			"range": "30, 60, 90, 120",
			"in_party_currency": 1,
		}
		report_output = self._report_runner.run(spec["report_name"], report_filters)
		fieldnames = _column_fieldnames(report_output.get("columns"))
		raw_rows = report_output.get("result")
		iterable_rows = raw_rows if isinstance(raw_rows, list | tuple) else ()

		fallback_currency = (
			requested_currency
			or (party_doc.get("default_currency") if hasattr(party_doc, "get") else None)
			or (company_doc.get("default_currency") if hasattr(company_doc, "get") else None)
			or DEFAULT_CURRENCY
		)

		party_balances: list[dict[str, str]] = []
		for raw_row in iterable_rows:
			mapped_row = _row_mapping(raw_row, fieldnames)
			if mapped_row is None or mapped_row.get("party") != clean_party:
				continue
			row_currency = str(mapped_row.get("currency") or fallback_currency).strip().upper()
			if requested_currency and row_currency != requested_currency:
				continue
			party_balances.append(
				{
					"currency": row_currency,
					"invoiced_amount": _decimal_text(mapped_row.get("invoiced")),
					"paid_amount": _decimal_text(mapped_row.get("paid")),
					"return_amount": _decimal_text(mapped_row.get(spec["return_column"])),
					"advance_amount": _decimal_text(mapped_row.get("advance")),
					"outstanding_amount": _decimal_text(mapped_row.get("outstanding")),
				}
			)

		primary = (
			party_balances[0]
			if party_balances
			else {
				"currency": str(fallback_currency).strip().upper(),
				"invoiced_amount": "0.00",
				"paid_amount": "0.00",
				"return_amount": "0.00",
				"advance_amount": "0.00",
				"outstanding_amount": "0.00",
			}
		)

		self.mark_private_response()
		summary = {
			"company": clean_company,
			"party_kind": normalized_kind,
			"party_type": spec["party_doctype"],
			"party": clean_party,
			"report_name": spec["report_name"],
			"balance_direction": spec["direction"],
			"currency": primary["currency"],
			"period": period,
			# The built-in summary reports are balances on this day. `from_date` does not limit them.
			"as_of": period["to_date"],
			"invoiced_amount": primary["invoiced_amount"],
			"paid_amount": primary["paid_amount"],
			"return_amount": primary["return_amount"],
			"advance_amount": primary["advance_amount"],
			"outstanding_amount": primary["outstanding_amount"],
		}
		if len(party_balances) > 1:
			summary["balances"] = party_balances
		return summary

	def list_invoices(
		self,
		*,
		company: str,
		party_kind: str = CUSTOMER,
		party: str | None = None,
		from_date: str | None = None,
		to_date: str | None = None,
		currency: str | None = None,
		limit: object = None,
	) -> dict:
		"""Read submitted Sales Invoice or Purchase Invoice records of an authorized company."""
		frappe = self._frappe
		self.require_signed_in_user()
		normalized_kind = _clean_party_kind(party_kind)
		spec = PARTY_SPECS[normalized_kind]
		self._gateway.require_erpnext(spec["invoice_kind"])

		clean_company = _clean_text(company, "company")
		clean_party = _clean_text(party, "party", required=False)
		period = _resolve_period(from_date, to_date)
		requested_currency = _clean_currency(currency)
		page_limit = _clean_limit(limit)

		company_doc = self.require_company_access(clean_company)
		invoice_doctype = spec["invoice_doctype"]
		# CC-P387: amounts need the role permission. Frappe opens a shared record without one, and
		# the Helpdesk ERPNext integration shares customers and documents with support agents.
		if not frappe.has_permission(invoice_doctype, "read", throw=False, ignore_share_permissions=True):
			raise frappe.PermissionError(frappe._("You do not have permission to read company invoices."))
		if clean_party is not None:
			self.require_party_access(spec["party_doctype"], clean_party, clean_company)

		party_field = spec["party_field"]
		query_filters: dict[str, object] = {
			"company": clean_company,
			"docstatus": 1,
			"posting_date": ["between", [period["from_date"], period["to_date"]]],
		}
		if clean_party is not None:
			query_filters[party_field] = clean_party
		if requested_currency is not None:
			query_filters["currency"] = requested_currency

		rows = frappe.get_list(
			invoice_doctype,
			filters=query_filters,
			fields=[
				"name",
				"company",
				party_field,
				"posting_date",
				"due_date",
				"currency",
				"party_account_currency",
				"grand_total",
				"outstanding_amount",
				"status",
			],
			order_by="posting_date desc, name desc",
			limit_page_length=page_limit,
		)

		fallback_currency = (
			requested_currency
			or (company_doc.get("default_currency") if hasattr(company_doc, "get") else None)
			or DEFAULT_CURRENCY
		)
		invoices: list[dict[str, object]] = []
		seen_currencies: set[str] = set()
		for row in rows or []:
			if row.get("company") != clean_company:
				continue
			frappe.has_permission(invoice_doctype, "read", doc=row["name"], throw=True)
			invoice_currency = str(row.get("currency") or fallback_currency).strip().upper()
			seen_currencies.add(invoice_currency)
			invoices.append(
				{
					"doctype": invoice_doctype,
					"name": row["name"],
					"company": clean_company,
					"party_kind": normalized_kind,
					"party": row.get(party_field),
					"posting_date": str(row.get("posting_date")),
					"due_date": str(row["due_date"]) if row.get("due_date") else None,
					"currency": invoice_currency,
					"grand_total": _decimal_text(row.get("grand_total")),
					"outstanding_amount": _decimal_text(row.get("outstanding_amount")),
					"outstanding_currency": _currency_code(row.get("party_account_currency"), invoice_currency),
					"status": row.get("status") or "Submitted",
				}
			)

		response_currency = (
			requested_currency
			or (next(iter(seen_currencies)) if len(seen_currencies) == 1 else str(fallback_currency).upper())
		)
		self.mark_private_response()
		return {
			"company": clean_company,
			"party_kind": normalized_kind,
			"party": clean_party,
			"doctype": invoice_doctype,
			"currency": response_currency,
			"period": period,
			"invoices": invoices,
		}

	def list_payments(
		self,
		*,
		company: str,
		party_kind: str | None = None,
		party: str | None = None,
		from_date: str | None = None,
		to_date: str | None = None,
		currency: str | None = None,
		limit: object = None,
	) -> dict:
		"""Read submitted Payment Entry records of an authorized company."""
		frappe = self._frappe
		self.require_signed_in_user()
		self._gateway.require_erpnext(PAYMENT)

		clean_company = _clean_text(company, "company")
		normalized_kind = _clean_party_kind(party_kind, required=False)
		clean_party = _clean_text(party, "party", required=False)
		if clean_party is not None and normalized_kind is None:
			raise BusinessDocumentRequestError(
				"The party_kind field is required when filtering payments by party."
			)
		period = _resolve_period(from_date, to_date)
		requested_currency = _clean_currency(currency)
		page_limit = _clean_limit(limit)

		company_doc = self.require_company_access(clean_company)
		# CC-P387: a shared payment is not enough to list the company's payment amounts.
		if not frappe.has_permission(PAYMENT_ENTRY_DOCTYPE, "read", throw=False, ignore_share_permissions=True):
			raise frappe.PermissionError(frappe._("You do not have permission to read company payments."))
		if clean_party is not None and normalized_kind is not None:
			self.require_party_access(PARTY_SPECS[normalized_kind]["party_doctype"], clean_party, clean_company)

		query_filters: dict[str, object] = {
			"company": clean_company,
			"docstatus": 1,
			"posting_date": ["between", [period["from_date"], period["to_date"]]],
		}
		if normalized_kind is not None:
			query_filters["party_type"] = PARTY_SPECS[normalized_kind]["party_doctype"]
		if clean_party is not None:
			query_filters["party"] = clean_party
		# A payment has two sides. The filter runs in the query, before the limit, on both of them.
		currency_filters = (
			{"paid_from_account_currency": requested_currency, "paid_to_account_currency": requested_currency}
			if requested_currency is not None
			else None
		)

		rows = frappe.get_list(
			PAYMENT_ENTRY_DOCTYPE,
			filters=query_filters,
			or_filters=currency_filters,
			fields=["name", "company", "posting_date"],
			order_by="posting_date desc, name desc",
			limit_page_length=page_limit,
		)

		fallback_currency = (
			requested_currency
			or (company_doc.get("default_currency") if hasattr(company_doc, "get") else None)
			or DEFAULT_CURRENCY
		)
		payments: list[dict[str, object]] = []
		seen_currencies: set[str] = set()
		for row in rows or []:
			payment_doc = frappe.get_doc(PAYMENT_ENTRY_DOCTYPE, row["name"])
			if payment_doc.get("company") != clean_company:
				continue
			frappe.has_permission(PAYMENT_ENTRY_DOCTYPE, "read", doc=payment_doc, throw=True)
			payment_type = payment_doc.get("payment_type")
			paid_currency = _currency_code(payment_doc.get("paid_from_account_currency"), fallback_currency)
			received_currency = _currency_code(payment_doc.get("paid_to_account_currency"), fallback_currency)
			# The party account is the source of a "Receive" payment and the target of a "Pay" payment.
			# ERPNext keeps the unallocated and allocated amounts in the currency of that account.
			payment_currency = paid_currency if payment_type == "Receive" else received_currency
			seen_currencies.add(payment_currency)
			doc_party_type = payment_doc.get("party_type")
			row_party_kind = (
				CUSTOMER
				if doc_party_type == CUSTOMER_DOCTYPE
				else (SUPPLIER if doc_party_type == SUPPLIER_DOCTYPE else None)
			)
			references = [
				{
					"reference_doctype": ref_row.get("reference_doctype"),
					"reference_name": ref_row.get("reference_name"),
					"allocated_amount": _decimal_text(ref_row.get("allocated_amount")),
				}
				for ref_row in (payment_doc.get("references") or [])
			]
			payments.append(
				{
					"doctype": PAYMENT_ENTRY_DOCTYPE,
					"name": payment_doc.name,
					"company": clean_company,
					"payment_type": payment_type,
					"party_kind": row_party_kind,
					"party": payment_doc.get("party"),
					"posting_date": str(payment_doc.get("posting_date")),
					"currency": payment_currency,
					"paid_amount": _decimal_text(payment_doc.get("paid_amount")),
					"paid_currency": paid_currency,
					"received_amount": _decimal_text(payment_doc.get("received_amount")),
					"received_currency": received_currency,
					"unallocated_amount": _decimal_text(payment_doc.get("unallocated_amount")),
					"reference_no": payment_doc.get("reference_no"),
					"status": payment_doc.get("status") or "Submitted",
					"references": references,
				}
			)

		response_currency = (
			requested_currency
			or (next(iter(seen_currencies)) if len(seen_currencies) == 1 else str(fallback_currency).upper())
		)
		self.mark_private_response()
		return {
			"company": clean_company,
			"party_kind": normalized_kind,
			"party": clean_party,
			"doctype": PAYMENT_ENTRY_DOCTYPE,
			"currency": response_currency,
			"period": period,
			"payments": payments,
		}
