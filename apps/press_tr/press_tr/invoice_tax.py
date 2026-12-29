# SPDX-License-Identifier: AGPL-3.0
"""CC-P208 (G-20): add Turkish VAT to the subscription invoice of a team in Turkey.

Press adds tax only to Indian invoices (``Invoice.apply_taxes_if_applicable``). This class extends
the "Invoice" class through ``extend_doctype_class``. Frappe puts it before the Press class, so
``super()`` runs Press's own step first.

The rate is not written in code. It is read from the "VAT Percentage" field of "Press Settings".

The rules for a team in Turkey follow the written answer of an accountant (29 December 2026). The
decision record is ``docs/decisions/0050-turkish-vat-currency-and-credit.md``.

- The invoice currency never removes the VAT. ``press_tr.exchange_rates`` writes the lira amounts.
- A credit top-up is an advance, so its invoice has no VAT. The VAT belongs to the service.
- The VAT is worked out on the whole service before any credit is used. Purchased credit pays the
  total with VAT. A balance that is too low leaves a debt, but it does not postpone the VAT.
- Gift credit used when the invoice is issued is a discount. Its amount includes VAT, so 120 lira
  lowers the net price by 100 lira. Gift credit used later only pays the issued invoice.
- A service paid only with gift credit keeps its full VAT, because a free service may be taxed on
  its market price. The code never applies a 100 percent discount on its own.
- ``vat_base`` is set only by these rules. An invoice that left Draft without it was issued under
  the earlier rule. It keeps that rule, so its amounts do not change.

CC-P335: a team in France, Germany, Spain, Sweden, Finland, the United Kingdom, Norway or
Switzerland gets the rule of ``press_tr.vat_rules``. That rule reads its rates from the dated
"PTR VAT Rate" table and works in any invoice currency. Press's early return for invoices paid
from the credit balance stays for these countries. Other countries get no VAT here.
"""

import frappe
from frappe import _

from press_tr.credit_sources import GIFT_CREDIT_SOURCES
from press_tr.pricing import CURRENCY, TURKEY_COUNTRY_NAMES
from press_tr.vat_rules import CrossBorderVat, TEAM_VAT_NUMBER, TEAM_VAT_NUMBER_VALID, cross_border_vat

SETTINGS = "Press Settings"
RATE_FIELD = "vat_percentage"
CREDIT_DOCTYPE = "Balance Transaction"
# Press writes off a smaller rest (``Invoice.calculate_amount_due``).
WRITE_OFF_LIMIT = 0.1


def vat_rate() -> float:
	rate = frappe.db.get_single_value(SETTINGS, RATE_FIELD)
	if not rate or frappe.utils.flt(rate) <= 0:
		frappe.throw(_("Set the VAT percentage in Press Settings.", context="press_tr"))
	return frappe.utils.flt(rate)


def vat_inside(amount: float, rate: float) -> float:
	"""The VAT part of an amount that includes VAT."""
	return frappe.utils.flt(amount * rate / (100 + rate), 2)


class InvoiceVat:
	# True only while ``finalize_invoice`` issues a draft.
	_issuing = False

	def finalize_invoice(self):
		self._issuing = self.status == "Draft"
		try:
			return super().finalize_invoice()
		finally:
			self._issuing = False

	def apply_taxes_if_applicable(self):
		super().apply_taxes_if_applicable()
		issued_country = self.get("vat_country")
		issued_rate = self.get("vat_rate") or 0
		issued_base = self.get("vat_base") or 0
		issued_gift = self.get("gift_discount") or 0
		self.vat_rate = 0
		self.vat_amount = 0
		self.vat_base = 0
		self.gift_discount = 0
		self.vat_country = None
		self.vat_reverse_charge = 0
		self.vat_note = None
		if self.type != "Subscription":
			return
		if issued_base and not self._is_open():
			# The team may have moved to another country since. The issued amounts stay.
			self.vat_country = issued_country
			self._add_turkish_vat(issued_rate, issued_gift)
			return
		team = frappe.db.get_value(
			"Team", self.team, ["country", TEAM_VAT_NUMBER, TEAM_VAT_NUMBER_VALID], as_dict=True
		)
		country = team.country if team else None
		if country in TURKEY_COUNTRY_NAMES:
			if self._is_open():
				self.vat_country = country
				self._add_turkish_vat(vat_rate(), self._gift_credit())
			elif self.payment_mode != "Prepaid Credits" and self.currency == CURRENCY:
				# Issued before the credit and currency rules. The earlier rule stays.
				self.vat_country = country
				self.add_vat(vat_rate())
		elif self.payment_mode != "Prepaid Credits" and CrossBorderVat.covers(country):
			decision = cross_border_vat().decide(team, self.vat_day())
			self.vat_country = decision.country
			self.vat_reverse_charge = int(decision.reverse_charge)
			self.vat_note = decision.note or None
			self.add_vat(decision.rate)

	def _is_open(self) -> bool:
		"""The amounts may still change: a draft, a new record or a draft that is being issued."""
		return self.status == "Draft" or self._issuing or bool(self.get("__islocal"))

	def _gift_credit(self) -> float:
		rows = self.get("credit_allocations") or []
		return frappe.utils.flt(sum(row.amount for row in rows if row.source in GIFT_CREDIT_SOURCES), 2)

	def _add_turkish_vat(self, rate: float, gift: float):
		"""Tax the whole service, then subtract the credit from the total with VAT."""
		flt = frappe.utils.flt
		vat = flt(self.total * rate / 100, 2)
		price = flt(self.total + vat, 2)
		if price - gift < WRITE_OFF_LIMIT:
			# Nothing is left to pay, so this would be a 100 percent discount.
			gift = 0
		if gift:
			vat = vat_inside(price - gift, rate)
		self.vat_rate = rate
		self.vat_amount = vat
		self.gift_discount = gift
		self.vat_base = flt(price - gift - vat, 2)
		due = flt(price - (self.applied_credits or 0), 2)
		# Press worked out its write-off from the net total. This one uses the total with VAT.
		self.write_off_amount = due if abs(due) < WRITE_OFF_LIMIT else 0
		if self.write_off_amount:
			due = 0
		# Press takes ``amount_due`` from the balance and shows it on its payment screens. Purchased
		# credit pays the total with VAT, so both fields carry the whole debt.
		self.amount_due = self.amount_due_with_tax = due

	def apply_credit_balance(self):
		if not self.get("vat_base"):
			return super().apply_credit_balance()
		credit_before = self.applied_credits or 0
		super().apply_credit_balance()
		if (self.applied_credits or 0) == credit_before:
			return
		self._record_credit_parts(credit_before)

	def _record_credit_parts(self, credit_before: float):
		"""Write the VAT and discount parts of the new credit movement for the accounting export."""
		flt = frappe.utils.flt
		taxed_before = max(credit_before - self.gift_discount, 0)
		taxed_after = max(self.applied_credits - self.gift_discount, 0)
		part = vat_inside(taxed_after, self.vat_rate) - vat_inside(taxed_before, self.vat_rate)
		movement = frappe.db.get_value(
			CREDIT_DOCTYPE,
			{"invoice": self.name, "type": "Applied To Invoice"},
			"name",
			order_by="creation desc",
		)
		discount = self.applied_credits - credit_before - (taxed_after - taxed_before)
		frappe.db.set_value(
			CREDIT_DOCTYPE,
			movement,
			{"ptr_vat_amount": flt(part, 2), "ptr_discount_amount": flt(discount, 2)},
		)

	def on_cancel(self):
		super().on_cancel()
		self._return_credit_parts()

	def _return_credit_parts(self):
		"""Take back the recorded VAT and discount on the credit rows that Press just returned."""
		flt = frappe.utils.flt
		# list-limit: the credit movements of one invoice, one for each payment from the balance.
		movements = frappe.get_all(
			CREDIT_DOCTYPE,
			filters={"invoice": self.name, "type": "Applied To Invoice", "docstatus": 1},
			fields=["ptr_vat_amount", "ptr_discount_amount"],
		)
		vat = flt(sum(row.ptr_vat_amount or 0 for row in movements), 2)
		has_discount = any(row.ptr_discount_amount for row in movements)
		if not vat and not has_discount:
			return
		# Press writes one row for each allocation, in the same order. Only the text names the invoice.
		# list-limit: the returned credit rows of one cancelled invoice.
		returned = frappe.get_all(
			CREDIT_DOCTYPE,
			filters={
				"team": self.team,
				"type": "Adjustment",
				"docstatus": 1,
				"description": f"Reversed on cancel of Invoice {self.name}",
			},
			fields=["name", "amount", "source"],
			order_by="creation asc, name asc",
		)
		expected = [(flt(row.amount, 2), row.source or "") for row in self.credit_allocations]
		if [(flt(row.amount, 2), row.source or "") for row in returned] != expected:
			frappe.throw(_("The returned credit rows of the cancelled invoice were not found.", context="press_tr"))
		gift_left = self.gift_discount or 0
		taxed_total = sum(row.amount for row in self.credit_allocations) - gift_left
		taxed = vat_returned = 0
		for allocation, row in zip(self.credit_allocations, returned, strict=True):
			# Gift credit used at issue comes first and was a discount. Later gift credit was a payment.
			gift = min(allocation.amount, gift_left) if allocation.source in GIFT_CREDIT_SOURCES else 0
			gift_left = flt(gift_left - gift, 2)
			taxed += allocation.amount - gift
			# The running total keeps the rounding rest out of the sum.
			vat_so_far = flt(vat * taxed / taxed_total, 2) if taxed_total else 0
			parts = {
				"ptr_vat_amount": flt(vat_returned - vat_so_far, 2),
				"ptr_discount_amount": -gift if has_discount else 0,
			}
			vat_returned = vat_so_far
			frappe.db.set_value(CREDIT_DOCTYPE, row.name, parts)

	def add_vat(self, rate: float):
		self.vat_rate = rate
		self.vat_amount = frappe.utils.flt(self.amount_due * rate / 100, 2)
		self.amount_due_with_tax = frappe.utils.flt(self.amount_due + self.vat_amount, 2)

	def vat_day(self):
		"""The rate of the last day of the billed period applies. A draft without one uses today."""
		return frappe.utils.getdate(self.get("period_end") or None)
