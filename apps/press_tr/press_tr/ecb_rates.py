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
- RUB uses the Bank of Russia (CBR) daily euro quotation. Only a same-day stored CBR
  rate can skip the download. A failed download never falls back to ECB or an older record.
- A Turkish lira invoice gets no ECB rate. Its TCMB rule (``press_tr.exchange_rates``) stays as it is.

The download uses the fixed ECB address and the safe reader of ``press_tr.exchange_rates``.
"""

import re
from datetime import date, datetime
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
RUBLE_SOURCE = "CBR"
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
		if currency == "RUB":
			continue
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


def parse_ruble(body: bytes) -> tuple[date, Decimal]:
	"""CBR quotes a nominal quantity of euros in rubles, with a decimal comma."""
	root = exchange_rates.parse_xml(body)
	euros = [row for row in root.all("Valute") if row.child_text("CharCode") == BASE_CURRENCY]
	if root.tag != "ValCurs" or len(euros) != 1:
		raise ValueError("Missing or ambiguous euro quotation.")
	day = datetime.strptime(root.attrib.get("Date", ""), "%d.%m.%Y").date()
	nominal = euros[0].child_text("Nominal") or ""
	quoted_rubles = euros[0].child_text("Value") or ""
	if not re.fullmatch(r"[1-9][0-9]*", nominal) or not re.fullmatch(r"[0-9]+(?:,[0-9]+)?", quoted_rubles):
		raise ValueError("Invalid euro quotation.")
	rate = exchange_rates._positive(quoted_rubles.replace(",", ".")) / Decimal(nominal)
	return day, exchange_rates._positive(rate)


class EcbRateBook:
	"""Records ECB rates and freezes them on invoices.

	``runtime`` is the ``frappe`` module and ``fetch`` returns the ECB file as bytes. Tests pass
	stand-ins for both. The product uses the real module and the fixed ECB address.
	"""

	def __init__(self, runtime=None, fetch=None, fetch_ruble=None):
		self._frappe = runtime or frappe
		self._fetch = fetch or (lambda: exchange_rates.download(exchange_rates.SOURCE_URLS[SOURCE]))

		self._fetch_ruble = fetch_ruble or (
			lambda: exchange_rates.download(exchange_rates.SOURCE_URLS[RUBLE_SOURCE])
		)

	def ruble_quote(self, day):
		try:
			published, rate = parse_ruble(self._fetch_ruble())
			if not 0 <= (day - published).days <= MAX_AGE_DAYS:
				raise ValueError("Invalid publication date.")
		except (ValueError, ArithmeticError) as exc:
			raise EcbRateError(
				self.translate(
					"No valid ruble rate was available from the Bank of Russia (CBR). The invoice was not issued."
				)
			) from exc
		return {"currency": "RUB", "source": RUBLE_SOURCE, "rate_date": published, "rate": rate}

	def translate(self, message):
		return self._frappe._(message, context="press_tr")

	def update(self, currency=None) -> dict:
		"""Fetch the ECB file once and record every currency. A known day is not written twice."""
		source = SOURCE
		if currency == "RUB":
			quote = self.ruble_quote(self._frappe.utils.getdate())
			day, rates, source = quote["rate_date"], {"RUB": quote["rate"]}, RUBLE_SOURCE
		else:
			try:
				day, rates = parse_rates(self._fetch())
			except ArithmeticError as exc:
				raise exchange_rates.RateSourceError("ECB rate is not a usable number.") from exc
			if day > self._frappe.utils.getdate():
				raise exchange_rates.RateSourceError("ECB rate date is in the future.")
		for currency, rate in sorted(rates.items()):
			name = f"{source}-{currency}-{day.isoformat()}"
			if not self._frappe.db.exists(DOCTYPE, name):
				record = self._frappe.get_doc(
					{"doctype": DOCTYPE, "currency": currency, "rate_date": day, "rate": str(rate)}
				)
				# ignore-permissions: no role may create ECB rate records. Only this update writes them.
				record.insert(set_name=name, ignore_permissions=True)
		return {"source": source, "rate_date": day.isoformat(), "currencies": sorted(rates)}

	def rate_on(self, currency: str, day) -> dict:
		"""Return the newest ECB rate of ``currency`` dated on or before ``day``."""
		day = _as_date(day)
		if currency == "RUB":
			name = f"{RUBLE_SOURCE}-RUB-{day.isoformat()}"
			stored = self._frappe.db.get_value(DOCTYPE, name, "rate")
			if stored is None:
				return self.ruble_quote(day)
			return {
				"currency": currency,
				"rate": Decimal(str(stored)),
				"rate_date": day,
				"source": RUBLE_SOURCE,
			}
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
				self.translate(
					"The first invoice {0} has no reference rate. The invoice was not issued."
				).format(first)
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
			if not all(
				exchange_rates.same_frozen_value(doc.get(field), before.get(field))
				for field in (*INVOICE_FIELDS, FIRST_INVOICE_FIELD, "currency")
			):
				self._frappe.throw(self.translate("You cannot change the reference rate of the invoice."))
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
			self._frappe.throw(str(exc), title=self.translate("Invoice has no reference rate"))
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
def refresh_rates(currency: str | None = None) -> dict:
	"""A System Manager starts the ECB rate update by hand."""
	frappe.only_for(OPERATOR_ROLE)
	if currency == "RUB":
		return update_ruble_rate()
	if currency is not None:
		frappe.throw(frappe._("Only RUB can be requested separately.", context="press_tr"))
	return update_ecb_rates()


def update_ruble_rate() -> dict:
	try:
		return EcbRateBook().update("RUB")
	except EcbRateError:
		frappe.throw(frappe._("The Bank of Russia ruble rate could not be updated.", context="press_tr"))
