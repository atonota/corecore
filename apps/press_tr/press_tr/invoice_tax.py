# SPDX-License-Identifier: AGPL-3.0
"""CC-P208 (G-20): add Turkish VAT to the Turkish lira invoice of a team in Turkey.

Press adds tax only to Indian invoices (``Invoice.apply_taxes_if_applicable``). This class extends
the "Invoice" class through ``extend_doctype_class``. Frappe puts it before the Press class, so
``super()`` runs Press's own tax step first. Press's early returns stay as they are: a credit
top-up invoice and an invoice paid from the credit balance get no VAT here. How credit top-ups
are taxed is a decision for the accountant, not for this code.

The rate is not written in code. It is read from the "VAT Percentage" field of "Press Settings".

CC-P335: a team in France, Germany, Spain, Sweden, Finland, the United Kingdom, Norway or
Switzerland gets the rule of ``press_tr.vat_rules``. That rule reads its rates from the dated
"PTR VAT Rate" table and works in any invoice currency. Other countries get no VAT here.
"""

import frappe
from frappe import _

from press_tr.pricing import CURRENCY, TURKEY_COUNTRY_NAMES
from press_tr.vat_rules import CrossBorderVat, TEAM_VAT_NUMBER, TEAM_VAT_NUMBER_VALID, cross_border_vat

SETTINGS = "Press Settings"
RATE_FIELD = "vat_percentage"


def vat_rate() -> float:
	rate = frappe.db.get_single_value(SETTINGS, RATE_FIELD)
	if not rate or frappe.utils.flt(rate) <= 0:
		frappe.throw(_("Set the VAT percentage in Press Settings.", context="press_tr"))
	return frappe.utils.flt(rate)


class InvoiceVat:
	def apply_taxes_if_applicable(self):
		super().apply_taxes_if_applicable()
		self.vat_rate = 0
		self.vat_amount = 0
		self.vat_country = None
		self.vat_reverse_charge = 0
		self.vat_note = None
		# Same early returns as Press's own tax step.
		if self.payment_mode == "Prepaid Credits" or self.type != "Subscription":
			return
		team = frappe.db.get_value(
			"Team", self.team, ["country", TEAM_VAT_NUMBER, TEAM_VAT_NUMBER_VALID], as_dict=True
		)
		country = team.country if team else None
		if country in TURKEY_COUNTRY_NAMES:
			if self.currency != CURRENCY:
				return
			self.vat_country = country
			self.add_vat(vat_rate())
		elif CrossBorderVat.covers(country):
			decision = cross_border_vat().decide(team, self.vat_day())
			self.vat_country = decision.country
			self.vat_reverse_charge = int(decision.reverse_charge)
			self.vat_note = decision.note or None
			self.add_vat(decision.rate)

	def add_vat(self, rate: float):
		self.vat_rate = rate
		self.vat_amount = frappe.utils.flt(self.amount_due * rate / 100, 2)
		self.amount_due_with_tax = frappe.utils.flt(self.amount_due + self.vat_amount, 2)

	def vat_day(self):
		"""The rate of the last day of the billed period applies. A draft without one uses today."""
		return frappe.utils.getdate(self.get("period_end") or None)
