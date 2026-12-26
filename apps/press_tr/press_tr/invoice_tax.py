# SPDX-License-Identifier: AGPL-3.0
"""CC-P208 (G-20): add Turkish VAT to the Turkish lira invoice of a team in Turkey.

Press adds tax only to Indian invoices (``Invoice.apply_taxes_if_applicable``). This class extends
the "Invoice" class through ``extend_doctype_class``. Frappe puts it before the Press class, so
``super()`` runs Press's own tax step first. Press's early returns stay as they are: a credit
top-up invoice and an invoice paid from the credit balance get no VAT here. How credit top-ups
are taxed is a decision for the accountant, not for this code.

The rate is not written in code. It is read from the "VAT Percentage" field of "Press Settings".
"""

import frappe
from frappe import _

from press_tr.pricing import CURRENCY, TURKEY_COUNTRY_NAMES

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
		if not self.vat_applies():
			return
		self.vat_rate = vat_rate()
		self.vat_amount = frappe.utils.flt(self.amount_due * self.vat_rate / 100, 2)
		self.amount_due_with_tax = frappe.utils.flt(self.amount_due + self.vat_amount, 2)

	def vat_applies(self) -> bool:
		# Same early returns as Press's own tax step.
		if self.payment_mode == "Prepaid Credits" or self.type != "Subscription":
			return False
		if self.currency != CURRENCY:
			return False
		return frappe.db.get_value("Team", self.team, "country") in TURKEY_COUNTRY_NAMES
