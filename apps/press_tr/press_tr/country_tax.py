# SPDX-License-Identifier: AGPL-3.0
"""Stop the invoice of a country without an approved tax rule.

Four rules can tax an invoice: Turkish VAT and the PTR VAT Rate table (``invoice_tax``), the
Canadian, Australian and US steps (``sales_tax``), and Press's own GST on Indian rupee invoices.
Before this check an invoice for any other country was finalized with zero tax and no warning.

``country_tax_register.json`` holds rates that were read from official sources. Every row waits for
a lawyer or an accountant (``pending_legal_review``), so no code charges with it. The register only
tells whether the rate is missing or waits for approval. To open a country, add its approved rate
to one of the four rules.

A draft is not stopped, so usage is still collected. Credit top-ups and invoices paid from the
credit balance keep the early return of Press's own tax step.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import frappe
from frappe import _

from press_tr.pricing import TURKEY_COUNTRY_NAMES
from press_tr.sales_tax import DatedRateTable, SalesTaxCalculator, configured_us_provider
from press_tr.vat_rules import CrossBorderVat

REGISTER_FILE = Path(__file__).with_name("country_tax_register.json")


@cache
def rates_waiting_for_approval() -> frozenset[str]:
	"""Country codes with a researched rate that nobody approved yet."""
	rows = json.loads(REGISTER_FILE.read_text(encoding="utf-8"))["rates"]
	return frozenset(row["country"] for row in rows if row["rate"] is not None)


class InvoiceCountryTaxCheck:
	def finalize_invoice(self):
		if self.type == "Subscription" and self.payment_mode != "Prepaid Credits":
			self.calculate_values()
			if frappe.utils.flt(self.amount_due) > 0:
				self._require_tax_rule()
		return super().finalize_invoice()

	def _require_tax_rule(self):
		country = frappe.db.get_value("Team", self.team, "country")
		# Press taxes Indian rupee invoices itself.
		if country in TURKEY_COUNTRY_NAMES or CrossBorderVat.covers(country) or self.gst:
			return
		code = self._sales_tax_country()
		calculator = SalesTaxCalculator(DatedRateTable.default(), us_provider=configured_us_provider())
		if calculator.applies(code):
			return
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
