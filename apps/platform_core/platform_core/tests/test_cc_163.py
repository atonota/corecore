# SPDX-License-Identifier: MIT
"""A foreign amount keeps its rate, the rate's date and the rate's source (CC-163).

The tests call the SDK's public API. Each case builds its own rate provider and its own data,
so one example cannot affect the other. The real provider is replaced only by test objects.
"""

import unittest
from datetime import date
from decimal import Decimal

from platform_core.sdk.foreign_amount import (
	CurrencyExchangeRates,
	ForeignAmount,
	MissingExchangeRateError,
	RateQuote,
	record_foreign_amount,
)


class DatedRates:
	"""Rate provider of one test. It answers only for the dates it holds and logs every question."""

	def __init__(self, quotes):
		self.quotes = dict(quotes)
		self.asked = []

	def rate(self, currency, base_currency, on_date):
		self.asked.append((currency, base_currency, on_date))
		return self.quotes.get((currency, base_currency, on_date))


class ForeignAmountTest(unittest.TestCase):
	def test_cc_163_a_dated_rate_repeats_the_same_calculation(self):
		on_date = date(2026, 12, 24)
		rates = DatedRates(
			{("USD", "TRY", on_date): RateQuote(Decimal("34.5012"), on_date, "TCMB 24.12.2026")}
		)

		record = record_foreign_amount(Decimal("100.50"), "usd", on_date, rates, base_currency="TRY")

		self.assertEqual(record.amount, Decimal("100.50"))
		self.assertEqual(record.currency, "USD")
		self.assertEqual(record.rate, Decimal("34.5012"))
		self.assertEqual(record.rate_date, on_date)
		self.assertEqual(record.source, "TCMB 24.12.2026")
		self.assertEqual(record.base_amount, Decimal("3467.37060"))

		# The provider later publishes another rate. The stored record still gives the same result.
		rates.quotes[("USD", "TRY", on_date)] = RateQuote(Decimal("40"), on_date, "changed")
		stored = ForeignAmount.from_dict(record.to_dict())
		self.assertEqual(stored, record)
		self.assertEqual(stored.recalculate(), record.base_amount)
		self.assertEqual(record.to_dict()["rate_date"], "2026-12-24")
		self.assertEqual(record.to_dict()["rate"], "34.5012")

	def test_cc_163_b_missing_holiday_rate_never_uses_today(self):
		holiday = date(2026, 12, 26)
		today = date.today()
		rates = DatedRates({("EUR", "TRY", today): RateQuote(Decimal("36.10"), today, "TCMB today")})

		with self.assertRaises(MissingExchangeRateError) as raised:
			record_foreign_amount(Decimal("10"), "EUR", holiday, rates, base_currency="TRY")

		self.assertEqual(rates.asked, [("EUR", "TRY", holiday)])
		self.assertEqual(raised.exception.on_date, holiday)

	def test_quote_of_another_date_is_rejected(self):
		holiday = date(2026, 12, 26)
		fallback = RateQuote(Decimal("36.10"), date(2026, 12, 25), "TCMB 25.12.2026")
		rates = DatedRates({("EUR", "TRY", holiday): fallback})

		with self.assertRaises(MissingExchangeRateError):
			record_foreign_amount(Decimal("10"), "EUR", holiday, rates, base_currency="TRY")

	def test_bad_input_is_rejected(self):
		on_date = date(2026, 12, 24)
		good = RateQuote(Decimal("2"), on_date, "source")
		cases = {
			"float amount": (1.5, "USD", on_date, good),
			"bad currency": (Decimal("1"), "US", on_date, good),
			"no date": (Decimal("1"), "USD", None, good),
			"zero rate": (Decimal("1"), "USD", on_date, RateQuote(Decimal("0"), on_date, "source")),
			"no source": (Decimal("1"), "USD", on_date, RateQuote(Decimal("2"), on_date, " ")),
		}
		for name, (amount, currency, day, quote) in cases.items():
			rates = DatedRates({("USD", "TRY", on_date): quote})
			with self.subTest(name), self.assertRaises(ValueError):
				record_foreign_amount(amount, currency, day, rates, base_currency="TRY")

	def test_same_currency_needs_no_provider_answer(self):
		on_date = date(2026, 12, 24)
		rates = DatedRates({})
		record = record_foreign_amount(Decimal("5"), "TRY", on_date, rates, base_currency="TRY")
		self.assertEqual(
			(record.rate, record.base_amount, record.source), (Decimal("1"), Decimal("5"), "same currency")
		)
		self.assertEqual(rates.asked, [])


class FakeDb:
	def __init__(self, rows):
		self.rows = rows
		self.filters = []

	def get_value(self, doctype, filters, fields, as_dict=False):
		self.filters.append((doctype, filters))
		return self.rows.get(filters["date"])


class CurrencyExchangeRatesTest(unittest.TestCase):
	def test_reads_only_the_exact_date(self):
		on_date = date(2026, 12, 24)
		db = FakeDb({on_date: {"name": "CE-0001", "exchange_rate": 34.5012, "date": on_date}})
		rates = CurrencyExchangeRates(db=db)

		quote = rates.rate("USD", "TRY", on_date)

		self.assertEqual(quote, RateQuote(Decimal("34.5012"), on_date, "Currency Exchange CE-0001"))
		self.assertIsNone(rates.rate("USD", "TRY", date(2026, 12, 26)))
		self.assertEqual(
			db.filters[0],
			("Currency Exchange", {"from_currency": "USD", "to_currency": "TRY", "date": on_date}),
		)


if __name__ == "__main__":
	unittest.main()
