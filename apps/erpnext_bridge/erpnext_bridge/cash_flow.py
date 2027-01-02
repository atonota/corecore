# SPDX-License-Identifier: MIT
"""Company cash flow read from ERPNext's built-in `Cash Flow` report (CC-P680).

Realized amounts come verbatim from the report's section totals (`Net Cash from Operations`,
`Investing`, `Financing` and `Net Change in Cash`). The report uses the indirect method, so an
invoiced but uncollected amount raises profit and receivables together and never reaches the
cash totals. Open invoice due dates are returned in a separate `forecast` list and are never
added to realized cash.
"""

from __future__ import annotations

from platform_core.sdk.business_documents import SALES_INVOICE, BusinessDocumentRequestError

from erpnext_bridge.accounting import (
	DEFAULT_CURRENCY,
	MAX_PAGE_LIMIT,
	PARTY_SPECS,
	ErpnextAccountingService,
	_clean_date,
	_clean_text,
	_decimal_text,
	_resolve_period,
)

CASH_FLOW_REPORT = "Cash Flow"
GL_ENTRY_DOCTYPE = "GL Entry"
PERIODICITIES = ("Monthly", "Quarterly", "Half-Yearly", "Yearly")
# ERPNext appends footer totals in this order. Footer rows have no `indent` key.
TOTAL_KEYS = ("operating", "investing", "financing", "net_change_in_cash")
NON_PERIOD_COLUMNS = {"section", "currency", "total"}


def _clean_periodicity(raw: object) -> str:
	if raw in (None, ""):
		return "Monthly"
	if raw not in PERIODICITIES:
		raise BusinessDocumentRequestError("The periodicity field must be Monthly, Quarterly, Half-Yearly or Yearly.")
	return str(raw)


class ErpnextCashFlowService(ErpnextAccountingService):
	"""Read realized cash movement per period and the separate due-date forecast of a company."""

	def get_cash_flow(
		self,
		*,
		company: str,
		from_date: str | None = None,
		to_date: str | None = None,
		periodicity: str | None = None,
		forecast_to_date: str | None = None,
	) -> dict:
		"""CC-P680-A/B: realized cash per period from ERPNext and open due dates marked as forecast."""
		self.require_signed_in_user()
		self._gateway.require_erpnext(SALES_INVOICE)
		clean_company = _clean_text(company, "company")
		period = _resolve_period(from_date, to_date)
		clean_periodicity = _clean_periodicity(periodicity)
		forecast_end = _clean_date(forecast_to_date, "forecast_to_date", required=False) or period["to_date"]
		if forecast_end < period["from_date"]:
			raise BusinessDocumentRequestError("The forecast_to_date field cannot be earlier than from_date.")

		company_doc = self.require_company_access(clean_company)
		self.require_report_access(CASH_FLOW_REPORT, GL_ENTRY_DOCTYPE)

		report_output = self._report_runner.run(
			CASH_FLOW_REPORT,
			{
				"company": clean_company,
				"filter_based_on": "Date Range",
				"period_start_date": period["from_date"],
				"period_end_date": period["to_date"],
				"periodicity": clean_periodicity,
				"accumulated_values": 0,
				"include_default_book_entries": 1,
			},
		)
		columns = report_output.get("columns") or []
		period_columns = [
			column
			for column in columns
			if isinstance(column, dict) and column.get("fieldname") not in NON_PERIOD_COLUMNS
			and column.get("fieldtype") == "Currency"
		]
		rows = [row for row in report_output.get("result") or [] if isinstance(row, dict) and row]
		totals = [row for row in rows if "indent" not in row]
		if len(totals) != len(TOTAL_KEYS):
			raise BusinessDocumentRequestError("The ERPNext Cash Flow report returned an unexpected layout.")
		totals_by_key = dict(zip(TOTAL_KEYS, totals, strict=True))
		profit_row = next((row for row in rows if row.get("parent_section") and "account" in row), {})

		periods = []
		for column in period_columns:
			fieldname = column["fieldname"]
			entry = {"key": fieldname, "label": column.get("label") or fieldname, "basis": "realized"}
			for total_key, total_row in totals_by_key.items():
				entry[total_key] = _decimal_text(total_row.get(fieldname))
			# Accrual profit includes uncollected invoices. It is shown for reference and is not cash.
			entry["accrual_profit"] = _decimal_text(profit_row.get(fieldname))
			periods.append(entry)

		self.mark_private_response()
		return {
			"company": clean_company,
			"report_name": CASH_FLOW_REPORT,
			"currency": str(company_doc.get("default_currency") or DEFAULT_CURRENCY).upper(),
			"period": period,
			"periodicity": clean_periodicity,
			"periods": periods,
			"realized_net_change_in_cash": _decimal_text(totals_by_key["net_change_in_cash"].get("total")),
			"forecast_period": {"from_date": period["from_date"], "to_date": forecast_end},
			"forecast": self._due_date_forecast(clean_company, period["from_date"], forecast_end),
		}

	def _open_invoices(self, doctype: str, party_field: str, company: str, start: str, end: str):
		offset = 0
		while True:
			rows = self._frappe.get_list(
				doctype,
				filters={
					"company": company,
					"docstatus": 1,
					"outstanding_amount": [">", 0],
					"due_date": ["between", [start, end]],
				},
				fields=["name", "company", party_field, "due_date", "currency", "party_account_currency", "outstanding_amount"],
				order_by="due_date asc, name asc",
				limit_start=offset,
				limit_page_length=MAX_PAGE_LIMIT,
			)
			if not rows:
				return
			yield from rows
			if len(rows) < MAX_PAGE_LIMIT:
				return
			offset += len(rows)

	def _due_date_forecast(self, company: str, from_date: str, to_date: str) -> list[dict]:
		"""List open submitted invoices due in the window. Invoice types the caller cannot read are skipped."""
		frappe = self._frappe
		forecast: list[dict] = []
		for party_kind, spec in PARTY_SPECS.items():
			invoice_doctype = spec["invoice_doctype"]
			if not frappe.has_permission(invoice_doctype, "read", throw=False, ignore_share_permissions=True):
				continue
			for row in self._open_invoices(invoice_doctype, spec["party_field"], company, from_date, to_date):
				if row.get("company") != company:
					continue
				frappe.has_permission(invoice_doctype, "read", doc=row["name"], throw=True)
				forecast.append(
					{
						"doctype": invoice_doctype,
						"name": row["name"],
						"party_kind": party_kind,
						"party": row.get(spec["party_field"]),
						"due_date": str(row.get("due_date")),
						"currency": str(row.get("party_account_currency") or row.get("currency") or DEFAULT_CURRENCY).upper(),
						"amount": _decimal_text(row.get("outstanding_amount")),
						"direction": "inflow" if spec["direction"] == "receivable" else "outflow",
						"basis": "forecast",
					}
				)
		forecast.sort(key=lambda entry: (entry["due_date"], entry["name"]))
		return forecast
