# SPDX-License-Identifier: AGPL-3.0
"""CC-P350: spread subscription revenue evenly over its service months (IFRS 15).

The product owner decided on 26 December 2026:

- The revenue of a paid subscription invoice is spread evenly over its service period
  (``period_start`` to ``period_end``). Each service month gets one "PTR Revenue Line" row.
- The rate is the ECB rate frozen on the invoice by CC-P337 (``press_tr.ecb_rates``). It never
  changes. The Turkish lira amount uses the ECB lira rate published on the same ECB day.
- A refund ends the subscription. The lines of the refunded months are cancelled and earlier
  lines stay. Two refunds are read:

  - an accepted iyzico refund ("PTR Iyzico Refund" with status "SUCCESS", CC-P204). Lines whose
    service month starts after the refund day are cancelled. The month of the refund day stays,
    because that month was served.
  - a refund invoice that names its first invoice in ``ecb_first_invoice`` (CC-P337). Its own
    ``period_start`` is the first refunded day. Lines from that day on are cancelled.
- The table is built and exported only by hand: the ``bench export-revenue-schedule`` command
  (``press_tr.commands``) or the ``export_revenue_schedule`` HTTP endpoint. No scheduled job runs.
- Nothing is written to a general ledger. Accounting stays with the accounting add-on.
"""

import calendar
from datetime import date, timedelta
from decimal import Decimal

import frappe

from press_tr import ecb_rates, exchange_rates

DOCTYPE = "PTR Revenue Line"
INVOICE_DOCTYPE = "Invoice"
IYZICO_REFUND_DOCTYPE = "PTR Iyzico Refund"
IYZICO_REFUND_ACCEPTED = "SUCCESS"
OPERATOR_ROLE = "System Manager"
ACTIVE, CANCELLED = "Active", "Cancelled"
# An invoice of these states has been paid. "Refunded" keeps the months before the refund.
PAID_STATES = ("Paid", "Refunded")
# A refund invoice counts once it is issued.
REFUND_STATES = ("Unpaid", "Paid", "Refunded")
LIRA = ecb_rates.TCMB_CURRENCY
RATE_PLACES = Decimal("0.000001")
# Press invoice type of a subscription. Prepaid credits and other types are not spread.
SUBSCRIPTION_TYPE = "Subscription"
INVOICE_FIELDS = (
	"name",
	"type",
	"team",
	"status",
	"currency",
	"total",
	"vat_base",
	"period_start",
	"period_end",
	"ecb_rate",
	"ecb_rate_date",
	"ecb_first_invoice",
)
EXPORT_FIELDS = (
	"name",
	"invoice",
	"team",
	"line_no",
	"line_count",
	"month_start",
	"month_end",
	"currency",
	"amount",
	"ecb_rate",
	"ecb_rate_date",
	"try_rate",
	"try_amount",
	"status",
	"cancelled_by",
)
# The longest service period one invoice may spread over. It also bounds the loop below.
MAX_MONTHS = 120


class RevenueLineError(ValueError):
	"""The invoice cannot be spread. ``args[0]`` tells why."""


def add_months(day: date, months: int) -> date:
	"""Move ``day`` by whole months. A missing day becomes the last day of that month."""
	month_index = day.month - 1 + months
	year, month = day.year + month_index // 12, month_index % 12 + 1
	return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def service_months(start: date, end: date) -> list[tuple[date, date]]:
	"""Split ``start``..``end`` into service months. The last month ends on ``end``."""
	if end < start:
		raise RevenueLineError("Invoice service period ends before it starts.")
	months = []
	while len(months) < MAX_MONTHS:
		month_start = add_months(start, len(months))
		month_end = add_months(start, len(months) + 1) - timedelta(days=1)
		if month_end >= end:
			months.append((month_start, end))
			return months
		months.append((month_start, month_end))
	raise RevenueLineError("Invoice service period is longer than 120 months.")


def split_evenly(total: Decimal, count: int) -> list[Decimal]:
	"""Give ``count`` equal parts. The last part takes the rounding rest, so the sum stays ``total``."""
	part = exchange_rates.commercial_round(total / count)
	return [part] * (count - 1) + [total - part * (count - 1)]


def _field(row, name):
	return ecb_rates._field(row, name)


def _text(field_value):
	if field_value is None:
		return None
	if isinstance(field_value, date):
		return field_value.isoformat()
	if isinstance(field_value, Decimal):
		return str(field_value)
	if isinstance(field_value, float):
		return str(Decimal(str(field_value)))
	if isinstance(field_value, int) and not isinstance(field_value, bool):
		return field_value
	return str(field_value)


MONEY_FIELDS = ("amount", "try_amount")
RATE_FIELDS = ("ecb_rate", "try_rate")


def _export_value(field, field_value):
	"""Frappe reads Float fields as floats. Money keeps two places and a rate keeps its digits."""
	if field_value is not None and field in MONEY_FIELDS:
		return str(exchange_rates.commercial_round(Decimal(str(field_value))))
	if field_value is not None and field in RATE_FIELDS:
		return format(Decimal(str(field_value)).normalize(), "f")
	if field_value is not None and field in ("line_no", "line_count"):
		return int(field_value)
	return _text(field_value)


class RevenueSchedule:
	"""Builds and exports the monthly revenue table.

	``runtime`` is the ``frappe`` module. Tests pass an in-memory stand-in. The product uses the
	real module.
	"""

	def __init__(self, runtime=None):
		self._frappe = runtime or frappe

	def _invoices(self):
		return self._frappe.get_all(
			INVOICE_DOCTYPE,
			filters={"status": ["in", sorted(set(PAID_STATES) | set(REFUND_STATES))]},
			fields=list(INVOICE_FIELDS),
			order_by="name asc",
		)

	def lira_rate(self, invoice) -> tuple[Decimal | None, Decimal]:
		"""Return the frozen ECB rate of the invoice and its lira rate for one unit of its currency."""
		currency = _field(invoice, "currency")
		if currency == LIRA:
			return None, Decimal("1")
		raw_rate, raw_day = _field(invoice, "ecb_rate"), _field(invoice, "ecb_rate_date")
		if not raw_rate or not raw_day:
			raise RevenueLineError("Invoice has no ECB rate.")
		ecb_rate = Decimal(str(raw_rate))
		day = exchange_rates._as_date(raw_day)
		# The lira rate of the same ECB file. A later file does not change it.
		lira_per_euro = self._frappe.db.get_value(
			ecb_rates.DOCTYPE, f"{ecb_rates.SOURCE}-{LIRA}-{day.isoformat()}", "rate"
		)
		if not lira_per_euro:
			raise RevenueLineError("No ECB lira rate is recorded for the invoice rate date.")
		return ecb_rate, Decimal(str(lira_per_euro)) / ecb_rate

	def lines_for(self, invoice) -> list[dict]:
		"""Return the revenue lines of one paid invoice. Nothing is written here."""
		# Gift credit is a discount, so the taxed amount without VAT is the revenue in Türkiye.
		net = _field(invoice, "vat_base") or _field(invoice, "total")
		total = exchange_rates.commercial_round(Decimal(str(net)))
		if not _field(invoice, "period_start") or not _field(invoice, "period_end"):
			raise RevenueLineError("Invoice has no service period.")
		months = service_months(
			exchange_rates._as_date(_field(invoice, "period_start")),
			exchange_rates._as_date(_field(invoice, "period_end")),
		)
		ecb_rate, lira_rate = self.lira_rate(invoice)
		amounts = split_evenly(total, len(months))
		# The lira parts follow the currency parts, so equal parts stay equal in lira too.
		lira_amounts = [exchange_rates.commercial_round(amount * lira_rate) for amount in amounts[:-1]]
		lira_amounts.append(exchange_rates.commercial_round(total * lira_rate) - sum(lira_amounts))
		name = _field(invoice, "name")
		return [
			{
				"doctype": DOCTYPE,
				"invoice": name,
				"team": _field(invoice, "team"),
				"line_no": number,
				"line_count": len(months),
				"month_start": month_start,
				"month_end": month_end,
				"currency": _field(invoice, "currency"),
				"amount": str(amount),
				"ecb_rate": None if ecb_rate is None else str(ecb_rate),
				"ecb_rate_date": None
				if ecb_rate is None
				else exchange_rates._as_date(_field(invoice, "ecb_rate_date")),
				"try_rate": "1" if ecb_rate is None else str(lira_rate.quantize(RATE_PLACES)),
				"try_amount": str(lira_amount),
				"status": ACTIVE,
				"cancelled_by": None,
			}
			for number, ((month_start, month_end), amount, lira_amount) in enumerate(
				zip(months, amounts, lira_amounts, strict=True), start=1
			)
		]

	def build(self) -> dict:
		"""Write the missing lines of every paid invoice, then cancel the refunded months."""
		built, cancelled, skipped = 0, 0, []
		invoices = list(self._invoices())
		for invoice in invoices:
			if (
				_field(invoice, "status") not in PAID_STATES
				or _field(invoice, "type") not in (None, "", SUBSCRIPTION_TYPE)
				or Decimal(str(_field(invoice, "total") or 0)) <= 0
			):
				continue
			name = _field(invoice, "name")
			try:
				lines = self.lines_for(invoice)
			except RevenueLineError as exc:
				skipped.append({"invoice": name, "reason": exc.args[0]})
				continue
			for line in lines:
				line_name = f"{name}-{line['line_no']:03d}"
				if self._frappe.db.exists(DOCTYPE, line_name):
					continue
				# ignore-permissions: no role may create revenue lines. Only this build writes them.
				self._frappe.get_doc(line).insert(set_name=line_name, ignore_permissions=True)
				built += 1
		for refund in invoices:
			if not _field(refund, "ecb_first_invoice") or _field(refund, "status") not in REFUND_STATES:
				continue
			if Decimal(str(_field(refund, "total") or 0)) >= 0:
				continue
			try:
				cancelled += self.cancel_from(refund)
			except RevenueLineError as exc:
				skipped.append({"invoice": _field(refund, "name"), "reason": exc.args[0]})
		for refund in self._frappe.get_all(
			IYZICO_REFUND_DOCTYPE,
			filters={"status": IYZICO_REFUND_ACCEPTED},
			fields=["name", "invoice", "team", "creation"],
			order_by="creation asc",
		):
			refund_day = exchange_rates._as_date(_field(refund, "creation"))
			cancelled += self._cancel_lines(
				_field(refund, "invoice"),
				lambda month_start, day=refund_day: month_start > day,
				_field(refund, "name"),
			)
		return {"built": built, "cancelled": cancelled, "skipped": skipped}

	def cancel_from(self, refund) -> int:
		"""Cancel the active lines of the first invoice from the refund's first service day on."""
		first = _field(refund, "ecb_first_invoice")
		owner = self._frappe.db.get_value(INVOICE_DOCTYPE, first, "team")
		# A refund of another team is treated like a refund of an unknown invoice.
		if owner is None or owner != _field(refund, "team"):
			raise RevenueLineError("Refund names an invoice of another team.")
		if not _field(refund, "period_start"):
			raise RevenueLineError("Refund has no service period.")
		refund_start = exchange_rates._as_date(_field(refund, "period_start"))
		return self._cancel_lines(
			first, lambda month_start: month_start >= refund_start, _field(refund, "name")
		)

	def _cancel_lines(self, invoice, refunded, cancelled_by) -> int:
		"""Cancel the active lines of ``invoice`` whose month start ``refunded`` accepts."""
		count = 0
		for line in self._frappe.get_all(
			DOCTYPE,
			filters={"invoice": invoice, "status": ACTIVE},
			fields=["name", "month_start"],
			order_by="line_no asc",
		):
			if not refunded(exchange_rates._as_date(_field(line, "month_start"))):
				continue
			self._frappe.db.set_value(
				DOCTYPE, _field(line, "name"), {"status": CANCELLED, "cancelled_by": cancelled_by}
			)
			count += 1
		return count

	def export(self, invoice=None, team=None) -> list[dict]:
		"""Return the table rows in invoice and month order. Dates and amounts are text."""
		filters = {key: wanted for key, wanted in (("invoice", invoice), ("team", team)) if wanted}
		rows = self._frappe.get_all(
			DOCTYPE, filters=filters, fields=list(EXPORT_FIELDS), order_by="invoice asc, line_no asc"
		)
		rows = sorted(rows, key=lambda row: (str(_field(row, "invoice")), int(_field(row, "line_no"))))
		return [
			{field: _export_value(field, _field(row, field)) for field in EXPORT_FIELDS if field != "name"}
			for row in rows
		]


def build_and_export(invoice=None, team=None) -> dict:
	"""Build the missing lines and return the table. The bench command and the HTTP endpoint call this."""
	schedule = RevenueSchedule()
	update_summary = schedule.build()
	return {**update_summary, "lines": schedule.export(invoice=invoice, team=team)}


@frappe.whitelist(methods=["POST"])
def export_revenue_schedule(invoice=None, team=None) -> dict:
	"""A System Manager builds and exports the revenue table by hand."""
	frappe.only_for(OPERATOR_ROLE)
	return build_and_export(invoice=invoice, team=team)
