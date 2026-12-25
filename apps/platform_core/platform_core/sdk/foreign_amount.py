# SPDX-License-Identifier: MIT
"""Foreign currency amounts stored with their rate, the rate's date and its source (CC-163).

The caller passes a rate provider object. The provider answers for one date only. When it has
no rate for that date, the amount is not recorded: today's rate is never used in its place.
The stored record repeats the same calculation later, even if the provider's rate changes.
Rounding, legal and accounting rules belong to the business application, not to this module.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Protocol

_CURRENCY = re.compile(r"[A-Z]{3}")


@dataclass(frozen=True, slots=True)
class RateQuote:
	"""One rate of a provider: base currency units for one unit of the foreign currency."""

	rate: Decimal
	rate_date: date
	source: str


class RateProvider(Protocol):
	def rate(self, currency: str, base_currency: str, on_date: date) -> RateQuote | None:
		"""Return the rate published for exactly this date, or None when there is none."""


class MissingExchangeRateError(LookupError):
	"""The provider has no rate for the requested date."""

	def __init__(self, currency: str, base_currency: str, on_date: date):
		super().__init__(f"No {currency}/{base_currency} rate for {on_date.isoformat()}")
		self.currency = currency
		self.base_currency = base_currency
		self.on_date = on_date


@dataclass(frozen=True, slots=True)
class ForeignAmount:
	amount: Decimal
	currency: str
	base_currency: str
	rate: Decimal
	rate_date: date
	source: str
	base_amount: Decimal

	def recalculate(self) -> Decimal:
		"""Repeat the calculation with the stored rate. No provider is asked."""
		return self.amount * self.rate

	def to_dict(self) -> dict:
		"""Text form for storage. Decimals stay exact and the date uses ISO 8601."""
		return {
			"amount": str(self.amount),
			"currency": self.currency,
			"base_currency": self.base_currency,
			"rate": str(self.rate),
			"rate_date": self.rate_date.isoformat(),
			"source": self.source,
			"base_amount": str(self.base_amount),
		}

	@classmethod
	def from_dict(cls, stored: dict) -> "ForeignAmount":
		record = cls(
			amount=_decimal(stored["amount"], "amount"),
			currency=_currency(stored["currency"]),
			base_currency=_currency(stored["base_currency"]),
			rate=_rate(_decimal(stored["rate"], "rate")),
			rate_date=date.fromisoformat(stored["rate_date"]),
			source=_source(stored["source"]),
			base_amount=_decimal(stored["base_amount"], "base_amount"),
		)
		if record.recalculate() != record.base_amount:
			raise ValueError("The stored base amount does not match the stored rate.")
		return record


def record_foreign_amount(
	amount: Decimal, currency: str, on_date: date, provider: RateProvider, *, base_currency: str
) -> ForeignAmount:
	"""Convert the amount with the provider's rate for `on_date` and keep the rate's date and source.

	Raises MissingExchangeRateError when the provider has no rate for exactly that date.
	"""
	amount = _decimal(amount, "amount")
	currency = _currency(currency)
	base_currency = _currency(base_currency)
	if type(on_date) is not date:
		raise ValueError("The rate date must be a date.")
	if currency == base_currency:
		return ForeignAmount(amount, currency, base_currency, Decimal(1), on_date, "same currency", amount)
	quote = provider.rate(currency, base_currency, on_date)
	if quote is None or quote.rate_date != on_date:
		raise MissingExchangeRateError(currency, base_currency, on_date)
	rate = _rate(_decimal(quote.rate, "rate"))
	return ForeignAmount(amount, currency, base_currency, rate, on_date, _source(quote.source), amount * rate)


class CurrencyExchangeRates:
	"""Rate provider over the site's native Frappe "Currency Exchange" records.

	It reads only the record of the exact date. It never takes the latest older record.
	"""

	def __init__(self, db=None):
		if db is None:
			import frappe

			db = frappe.db
		self._db = db

	def rate(self, currency: str, base_currency: str, on_date: date) -> RateQuote | None:
		row = self._db.get_value(
			"Currency Exchange",
			{"from_currency": currency, "to_currency": base_currency, "date": on_date},
			["name", "exchange_rate", "date"],
			as_dict=True,
		)
		if not row or row.get("exchange_rate") is None:
			return None
		return RateQuote(Decimal(str(row["exchange_rate"])), on_date, f"Currency Exchange {row['name']}")


def _decimal(raw_number, name: str) -> Decimal:
	if isinstance(raw_number, (bool, float)):
		raise ValueError(f"The {name} must be exact, not a float.")
	try:
		number = Decimal(raw_number) if isinstance(raw_number, (Decimal, int, str)) else None
	except InvalidOperation:
		number = None
	if number is None or not number.is_finite():
		raise ValueError(f"The {name} is not a number.")
	return number


def _rate(rate: Decimal) -> Decimal:
	if rate <= 0:
		raise ValueError("The rate must be greater than zero.")
	return rate


def _currency(code) -> str:
	if not isinstance(code, str) or not _CURRENCY.fullmatch(code.strip().upper()):
		raise ValueError("The currency must be a three-letter code.")
	return code.strip().upper()


def _source(source) -> str:
	if not isinstance(source, str) or not source.strip():
		raise ValueError("The rate source is required.")
	return source.strip()
