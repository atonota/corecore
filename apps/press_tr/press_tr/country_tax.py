# SPDX-License-Identifier: AGPL-3.0
"""Stop the invoice of a country without an approved tax rule.

Four rules can tax an invoice: Turkish VAT and the PTR VAT Rate table (``invoice_tax``), the
Canadian, Australian and US steps (``sales_tax``), and Press's own GST on Indian rupee invoices.
Before this check an invoice for any other country was finalized with zero tax and no warning.

``country_tax_register.json`` holds rates that were read from official sources. Every row waits for
a lawyer or an accountant (``pending_legal_review``), so no code charges with it. The register only
tells whether the rate is missing or waits for approval. To open a country, add its approved rate
to one of the four rules.

A draft is not stopped, so usage is still collected. The amount before credits decides: an invoice
that the credit balance would pay is stopped too, because the top-up carries no tax either. Outside
Turkey, invoices in "Prepaid Credits" mode keep the early return of Press's own tax step. Turkish
teams never reach a stop here. Their VAT is decided in ``invoice_tax`` alone, before credit is used.

Press's hourly job finalizes only the drafts of the month that just ended. After a rate is
approved, an operator finalizes the older stopped drafts by hand.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import frappe
from frappe import _

from press_tr.pricing import TURKEY_COUNTRY_NAMES
from press_tr.sales_tax import DatedRateTable, SalesTaxCalculator, configured_us_provider
from press_tr.vat_rules import (
	TEAM_VAT_NUMBER,
	TEAM_VAT_NUMBER_VALID,
	CrossBorderVat,
	cross_border_vat,
)

REGISTER_FILE = Path(__file__).with_name("country_tax_register.json")


@cache
def rates_waiting_for_approval() -> frozenset[str]:
	"""Country codes with a researched rate that waits for a lawyer or an accountant."""
	rows = json.loads(REGISTER_FILE.read_text(encoding="utf-8"))["rates"]
	return frozenset(
		row["country"] for row in rows if row["rate"] is not None and row["review"] == "pending_legal_review"
	)


class InvoiceCountryTaxCheck:
	def finalize_invoice(self):
		paid = self.status == "Paid" and self.docstatus == 1
		if self.type == "Subscription" and not paid:
			self.calculate_values()
			if frappe.utils.flt(self.amount_due) > 0:
				self._require_tax()
		return super().finalize_invoice()

	def _require_tax(self):
		if self.get("vat_base"):
			# It already has Turkish VAT, also when the team has moved to another country since.
			return
		country = frappe.db.get_value("Team", self.team, "country")
		if country in TURKEY_COUNTRY_NAMES:
			return
		code = self._sales_tax_country()
		calculator = SalesTaxCalculator(DatedRateTable.default(), us_provider=configured_us_provider())
		if CrossBorderVat.covers(country):
			# The credit rule adds no VAT, but a country without a rate still stops the invoice.
			team = frappe.db.get_value(
				"Team", self.team, ["country", TEAM_VAT_NUMBER, TEAM_VAT_NUMBER_VALID], as_dict=True
			)
			decision = cross_border_vat().decide(team, self.vat_day())
			taxed = decision.rate or decision.reverse_charge
		elif calculator.applies(code):
			# An explicit zero line of the provider names its source, so it counts as an answer.
			taxed = self.sales_tax_lines or self.payment_mode == "Prepaid Credits"
		else:
			# Press taxes Indian rupee invoices itself. In credit mode it adds no GST line.
			indian_credit = code == "IN" and self.currency == "INR" and self.payment_mode == "Prepaid Credits"
			taxed = self.gst or indian_credit
		if not taxed:
			self._stop(country, code)

	def _stop(self, country: str | None, code: str):
		if code in rates_waiting_for_approval():
			frappe.throw(
				_(
					"The tax rate of this country waits for approval. The invoice cannot be issued: {0}",
					context="press_tr",
				).format(country)
			)
		frappe.throw(
			_(
				"There is no tax rate for this country. The invoice cannot be issued: {0}",
				context="press_tr",
			).format(country or "-")
		)
