# SPDX-License-Identifier: MIT
"""CC-P680: company cash flow read from ERPNext's built-in `Cash Flow` report.

- CC-P680-A: realized cash movement of two periods matches the report; open invoice due dates are
  returned separately and marked as forecast.
- CC-P680-B: an uncollected amount is never counted as realized cash. Unauthorized callers get 403.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p680 -v)
"""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p384 import (
	ACCOUNTANT_ALPHA,
	ACCOUNTANT_BETA,
	COMPANY_ALPHA,
	STAFF_NO_FINANCE,
	AccountingTrialCase,
	AccountingTrialSite,
	FakePermissionError,
)

# ERPNext `Cash Flow` output for the trial company: section header, detail rows, footer totals.
CASH_FLOW_PERIODS = {"nov_2026": "Nov 2026", "dec_2026": "Dec 2026"}
CASH_FLOW_ROWS = (
	("header", "'Cash Flow from Operations'", None),
	("profit", "'Profit for the year'", {"nov_2026": 400.0, "dec_2026": 700.0}),
	("detail", "Net Change in Accounts Receivable", {"nov_2026": -150.0, "dec_2026": -1600.0}),
	("detail", "Net Change in Accounts Payable", {"nov_2026": 0.0, "dec_2026": 1100.0}),
	("total", "'Net Cash from Operations'", {"nov_2026": 250.0, "dec_2026": 200.0}),
	("header", "'Cash Flow from Investing'", None),
	("total", "'Net Cash from Investing'", {"nov_2026": 0.0, "dec_2026": 0.0}),
	("header", "'Cash Flow from Financing'", None),
	("detail", "Net Change in Equity", {"nov_2026": 300.0, "dec_2026": 0.0}),
	("total", "'Net Cash from Financing'", {"nov_2026": 300.0, "dec_2026": 0.0}),
	("total", "'Net Change in Cash'", {"nov_2026": 550.0, "dec_2026": 200.0}),
)


class CashFlowTrialSite(AccountingTrialSite):
	"""The `cc-p384` two-company trial site plus the ERPNext `Cash Flow` report on `GL Entry`."""

	def __init__(self):
		super().__init__()
		self.tables["Report"]["Cash Flow"] = {
			"doctype": "Report",
			"name": "Cash Flow",
			"ref_doctype": "GL Entry",
			"report_type": "Script Report",
			"permitted_users": {ACCOUNTANT_ALPHA, ACCOUNTANT_BETA},
		}
		for accountant in (ACCOUNTANT_ALPHA, ACCOUNTANT_BETA):
			self.permissions[accountant]["GL Entry"] = {"read", "report"}
		self.outstanding_conditions: list[object] = []

	def get_list(self, doctype, filters=None, **options):
		"""Apply ERPNext's `[">", 0]` condition on `outstanding_amount`; the base site knows only equality."""
		active_filters = dict(filters or {})
		minimum = active_filters.pop("outstanding_amount", None)
		offset = options.pop("limit_start", 0)
		limit = options.pop("limit_page_length", 20)
		rows = super().get_list(doctype, filters=active_filters, limit_page_length=len(self.tables[doctype]), **options)
		if minimum is None:
			return rows[offset:offset + limit]
		self.outstanding_conditions.append(minimum)
		rows = [row for row in rows if float(row.get("outstanding_amount") or 0) > float(minimum[1])]
		return rows[offset:offset + limit]

	def run_erpnext_report(self, report_name, filters=None, ignore_prepared_report=False):
		if report_name != "Cash Flow":
			return super().run_erpnext_report(report_name, filters, ignore_prepared_report)
		self.report_calls.append((report_name, copy.deepcopy(dict(filters or {}))))
		if not self.get_doc("Report", report_name).is_permitted():
			raise FakePermissionError("Report role check refused the report.")
		columns = [{"fieldname": "section", "fieldtype": "Link"}, {"fieldname": "currency", "fieldtype": "Link"}]
		columns += [{"fieldname": key, "label": label, "fieldtype": "Currency"} for key, label in CASH_FLOW_PERIODS.items()]
		columns.append({"fieldname": "total", "label": "Total", "fieldtype": "Currency"})
		report_rows: list[dict] = []
		section = None
		for kind, label, amounts in CASH_FLOW_ROWS:
			if kind == "header":
				section = label.strip("'")
				report_rows.append({"section": label, "parent_section": None, "indent": 0.0, "currency": "TRY"})
				continue
			row = {"section": label, "currency": "TRY", **amounts, "total": sum(amounts.values())}
			if kind != "total":
				row.update({"parent_section": section, "indent": 1})
			if kind == "profit":
				row["account"] = label
			report_rows.append(row)
			if kind == "total" and label != "'Net Change in Cash'":
				report_rows.append({})
		return {"columns": columns, "result": report_rows}


class CashFlowAcceptanceTest(AccountingTrialCase):
	"""Call `get_cash_flow` through `hooks.py` like the product does."""

	def read(self, site: CashFlowTrialSite, **params) -> dict:
		return self.call_bridge(
			site,
			"get_cash_flow",
			company=COMPANY_ALPHA,
			from_date="2026-11-01",
			to_date="2026-12-31",
			**params,
		)

	def test_cc_p680_a_two_periods_match_report_and_due_dates_are_forecast(self):
		site = CashFlowTrialSite()
		flow = self.read(site, forecast_to_date="2027-01-31")

		report_name, filters = site.report_calls[-1]
		self.assertEqual(report_name, "Cash Flow")
		self.assertEqual(filters["filter_based_on"], "Date Range")
		self.assertEqual((filters["period_start_date"], filters["period_end_date"]), ("2026-11-01", "2026-12-31"))
		self.assertEqual(filters["periodicity"], "Monthly")

		self.assertEqual(flow["currency"], "TRY")
		self.assertEqual([period["label"] for period in flow["periods"]], ["Nov 2026", "Dec 2026"])
		nov, dec = flow["periods"]
		self.assertEqual((nov["operating"], nov["financing"], nov["net_change_in_cash"]), ("250.00", "300.00", "550.00"))
		self.assertEqual((dec["operating"], dec["investing"], dec["net_change_in_cash"]), ("200.00", "0.00", "200.00"))
		self.assertEqual({period["basis"] for period in flow["periods"]}, {"realized"})
		self.assertEqual(flow["realized_net_change_in_cash"], "750.00")

		forecast = [(row["name"], row["direction"], row["amount"], row["due_date"], row["basis"]) for row in flow["forecast"]]
		self.assertEqual(
			forecast,
			[
				("ACC-SINV-2026-00001", "inflow", "1600.00", "2027-01-10", "forecast"),
				("ACC-PINV-2026-00002", "outflow", "1100.00", "2027-01-12", "forecast"),
			],
		)
		self.assertEqual(site.outstanding_conditions, [[">", 0], [">", 0]])
		self.assertEqual(site.response_headers.get("Cache-Control"), "private, no-store")

	def test_forecast_includes_the_second_page_and_checks_each_invoice_permission(self):
		site = CashFlowTrialSite()
		invoices = site.tables["Sales Invoice"]
		original = invoices["ACC-SINV-2026-00001"]
		for index in range(100):
			name = f"EXTRA-{index:03}"
			invoices[name] = original | {"name": name}
		with patch.object(site, "has_permission", wraps=site.has_permission) as permissions:
			flow = self.read(site, forecast_to_date="2027-01-31")
		sales = {row["name"] for row in flow["forecast"] if row["doctype"] == "Sales Invoice"}
		self.assertEqual(len(sales), 101)
		for name in sales:
			permissions.assert_any_call("Sales Invoice", "read", doc=name, throw=True)

	def test_cc_p680_b_uncollected_amount_is_not_realized_cash(self):
		site = CashFlowTrialSite()
		flow = self.read(site)

		dec = flow["periods"][1]
		# 2500 was invoiced in December and 1600 of it is still open: only the collected part is cash.
		self.assertEqual(dec["accrual_profit"], "700.00")
		self.assertEqual(dec["net_change_in_cash"], "200.00")
		self.assertNotIn("2500", str(flow["periods"]))
		self.assertNotIn("1600", str(flow["periods"]))
		self.assertEqual(flow["forecast"], [])

		for caller in ("Guest", ACCOUNTANT_BETA, STAFF_NO_FINANCE):
			denied_site = CashFlowTrialSite()
			denied_site.user = caller
			with self.assertRaises(FakePermissionError) as refusal:
				self.read(denied_site)
			self.assertEqual(refusal.exception.http_status_code, 403)
			self.assertEqual(denied_site.report_calls, [])
			self.assertNotIn("550", str(refusal.exception))


del AccountingTrialCase


if __name__ == "__main__":
	unittest.main()
