# SPDX-License-Identifier: AGPL-3.0
"""CC-P337: ECB reference rates for invoices in other currencies.

The product owner decided on 26 December 2026 that an invoice in a currency other than the Turkish
lira keeps the European Central Bank (ECB) reference rate of the day it is issued. ECB gives every
rate as units of a currency for one euro. Every currency in the ECB daily file is recorded, for
example GBP, CHF, SEK, NOK, CAD, AUD and USD.

- The rates are fetched only by hand: the ``bench update-ecb-rates`` command
  (``press_tr.commands``) or the ``refresh_rates`` HTTP endpoint. No scheduled job is added.
- When an invoice leaves Draft, the newest recorded rate on or before that day is written on the
  invoice with its date and source. The rate never changes after that.
- A refund or a subscription change names its first invoice in ``ecb_first_invoice``. It then uses
  the rate of that first invoice, not the rate of its own day.
- ECB publishes no Russian ruble (RUB) rate. A ruble invoice is refused with a clear reason. The
  product owner chooses the ruble source later.
- A Turkish lira invoice gets no ECB rate. Its TCMB rule (``press_tr.exchange_rates``) stays as it is.

The download uses the fixed ECB address and the safe reader of ``press_tr.exchange_rates``.
"""

import re
from datetime import date
from decimal import Decimal

import frappe

from press_tr import exchange_rates

DOCTYPE = "PTR ECB Rate"
INVOICE_DOCTYPE = "Invoice"
SOURCE = "ECB"
BASE_CURRENCY = "EUR"
OPERATOR_ROLE = "System Manager"
# A Turkish lira invoice keeps the TCMB rule of press_tr.exchange_rates.
TCMB_CURRENCY = "TRY"
# ECB does not publish these currencies. The product owner chooses their source.
UNPUBLISHED = {"RUB": "Russian ruble"}
# The longest ECB gap is the Easter break: no rate from Thursday to Tuesday. A week is enough.
MAX_AGE_DAYS = 7
CURRENCY_CODE = re.compile(r"\A[A-Z]{3}\Z")
INVOICE_FIELDS = ("ecb_rate", "ecb_rate_date", "ecb_rate_source")
FIRST_INVOICE_FIELD = "ecb_first_invoice"


class EcbRateError(ValueError):
	"""The invoice cannot get an ECB rate. ``message`` tells the user why."""


def parse_rates(body: bytes) -> tuple[date, dict[str, Decimal]]:
	"""Read every currency of the ECB daily file. A rate is units of the currency for one euro."""
	root = exchange_rates.parse_xml(body)
	days = [cube for outer in root.all("Cube") for cube in outer.all("Cube") if "time" in cube.attrib]
	if len(days) != 1:
		raise ValueError("ECB answer has an unexpected shape.")
	day = date.fromisoformat(days[0].attrib["time"])
	rates = {}
	for row in days[0].all("Cube"):
		currency = str(row.attrib.get("currency", "")).strip()
		if not CURRENCY_CODE.match(currency) or currency in rates:
			raise ValueError("ECB answer has an unexpected currency code.")
		rates[currency] = exchange_rates._positive(row.attrib.get("rate"))
	if not rates:
		raise ValueError("ECB answer has no rate.")
	return day, rates


def _as_date(raw_date) -> date:
	return exchange_rates._as_date(raw_date)


def _field(row, name):
	if row is None:
		return None
	getter = getattr(row, "get", None)
	return getter(name) if callable(getter) else getattr(row, name, None)


class EcbRateBook:
	"""Records ECB rates and freezes them on invoices.

	``runtime`` is the ``frappe`` module and ``fetch`` returns the ECB file as bytes. Tests pass
	stand-ins for both. The product uses the real module and the fixed ECB address.
	"""

	def __init__(self, runtime=None, fetch=None):
		self._frappe = runtime or frappe
		self._fetch = fetch or (lambda: exchange_rates.download(exchange_rates.SOURCE_URLS[SOURCE]))

	def translate(self, message):
		return self._frappe._(message, context="press_tr")

	def update(self) -> dict:
		"""Fetch the ECB file once and record every currency. A known day is not written twice."""
		try:
			day, rates = parse_rates(self._fetch())
		except ArithmeticError as exc:
			raise exchange_rates.RateSourceError("ECB rate is not a usable number.") from exc
		if day > self._frappe.utils.getdate():
			raise exchange_rates.RateSourceError("ECB rate date is in the future.")
		for currency, rate in sorted(rates.items()):
			name = f"{SOURCE}-{currency}-{day.isoformat()}"
			if not self._frappe.db.exists(DOCTYPE, name):
				record = self._frappe.get_doc(
					{"doctype": DOCTYPE, "currency": currency, "rate_date": day, "rate": str(rate)}
				)
				# ignore-permissions: no role may create ECB rate records. Only this update writes them.
				record.insert(set_name=name, ignore_permissions=True)
		return {"source": SOURCE, "rate_date": day.isoformat(), "currencies": sorted(rates)}

	def rate_on(self, currency: str, day) -> dict:
		"""Return the newest ECB rate of ``currency`` dated on or before ``day``."""
		day = _as_date(day)
		if currency in UNPUBLISHED:
			raise EcbRateError(
				self.translate(
					"ECB publishes no rate for the {0} ({1}). The invoice was not issued. "
					"The product owner must choose a source for this currency."
				).format(UNPUBLISHED[currency], currency)
			)
		if currency == BASE_CURRENCY:
			return {"currency": currency, "rate": Decimal("1"), "rate_date": day, "source": SOURCE}
		rows = self._frappe.get_all(
			DOCTYPE,
			filters={"currency": currency, "rate_date": ["<=", day]},
			fields=["currency", "rate_date", "rate"],
			order_by="rate_date desc",
			limit=1,
		)
		if not rows:
			raise EcbRateError(
				self.translate(
					"No ECB rate for {0} is recorded on or before {1}. The invoice was not issued. "
					"Update the ECB rates and issue the invoice again."
				).format(currency, day.isoformat())
			)
		row = max(rows, key=lambda found: _as_date(_field(found, "rate_date")))
		rate_date = _as_date(_field(row, "rate_date"))
		if (day - rate_date).days > MAX_AGE_DAYS:
			raise EcbRateError(
				self.translate(
					"The newest ECB rate for {0} is older than {1} days. The invoice was not issued. "
					"Update the ECB rates and issue the invoice again."
				).format(currency, MAX_AGE_DAYS)
			)
		return {
			"currency": currency,
			"rate": Decimal(str(_field(row, "rate"))),
			"rate_date": rate_date,
			"source": SOURCE,
		}

	def first_invoice_rate(self, doc) -> dict:
		"""Return the frozen rate of the first invoice of a refund or a subscription change."""
		first = doc.get(FIRST_INVOICE_FIELD)
		row = self._frappe.db.get_value(
			INVOICE_DOCTYPE, first, ["team", "currency", *INVOICE_FIELDS], as_dict=True
		)
		# An invoice of another team is treated like an unknown invoice.
		if not _field(row, "ecb_rate") or _field(row, "team") != doc.get("team"):
			raise EcbRateError(
				self.translate("The first invoice {0} has no ECB rate. The invoice was not issued.").format(
					first
				)
			)
		if _field(row, "currency") != doc.get("currency"):
			raise EcbRateError(
				self.translate(
					"The first invoice {0} uses another currency. The invoice was not issued."
				).format(first)
			)
		return {
			"rate": Decimal(str(_field(row, "ecb_rate"))),
			"rate_date": _as_date(_field(row, "ecb_rate_date")),
			"source": _field(row, "ecb_rate_source"),
		}

	def freeze_on_invoice(self, doc) -> None:
		"""Write the ECB rate when the invoice leaves Draft. The rate never changes after that."""
		before = doc.get_doc_before_save()
		frozen = bool(before and before.get("ecb_rate"))
		if frozen:
			if any(
				str(doc.get(field) or "") != str(before.get(field) or "")
				for field in (*INVOICE_FIELDS, FIRST_INVOICE_FIELD)
			):
				self._frappe.throw(self.translate("You cannot change the ECB rate of the invoice."))
			return
		currency = doc.get("currency")
		if doc.get("status") == "Draft" or not currency or currency == TCMB_CURRENCY:
			# Only this method writes the rate. A rate typed on a draft is dropped.
			for field in INVOICE_FIELDS:
				setattr(doc, field, None)
			return
		if before is not None and before.get("status") != "Draft":
			return
		try:
			if doc.get(FIRST_INVOICE_FIELD):
				rate = self.first_invoice_rate(doc)
			else:
				rate = self.rate_on(currency, self._frappe.utils.getdate())
		except EcbRateError as exc:
			self._frappe.throw(str(exc), title=self.translate("Invoice has no ECB rate"))
			return
		doc.ecb_rate = str(rate["rate"])
		doc.ecb_rate_date = rate["rate_date"]
		doc.ecb_rate_source = rate["source"]


def set_invoice_ecb_rate(doc, method=None):
	"""Invoice ``validate`` hook (hooks.py)."""
	EcbRateBook().freeze_on_invoice(doc)


def update_ecb_rates() -> dict:
	"""Fetch and record today's ECB rates. The bench command and the HTTP endpoint call this."""
	book = EcbRateBook()
	try:
		return book.update()
	except ValueError as exc:
		title = book.translate("ECB rates could not be updated")
		frappe.log_error(title=title, message=f"{SOURCE}: {type(exc).__name__}")
		frappe.throw(
			book.translate("ECB rates could not be updated. The old rates stay in use."), title=title
		)


@frappe.whitelist(methods=["POST"])
def refresh_rates() -> dict:
	"""A System Manager starts the ECB rate update by hand."""
	frappe.only_for(OPERATOR_ROLE)
	return update_ecb_rates()
