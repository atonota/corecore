# SPDX-License-Identifier: AGPL-3.0
"""CC-P335: VAT rules for the EU, the United Kingdom, Norway and Switzerland.

The product owner decided on 26 December 2026 which markets get a VAT rule:
France, Germany, Spain, Sweden and Finland follow the EU rule. The United Kingdom, Norway and
Switzerland each have their own rule. Türkiye keeps its rule in ``invoice_tax``.

Two cases exist for a team billed in one of these countries:

- The team has a VAT number of its own country and the number is confirmed. This is a sale to a
  business. The invoice has no VAT and carries the reverse charge note of the rule.
- Otherwise the sale is a sale to a consumer. The rate of the team's country applies.

Rates are not written in code. They live in the dated "PTR VAT Rate" table. The row with the
latest start date on or before the invoice day applies. When the country has no such row, the
invoice is refused with a clear error, so no invoice is issued with a guessed rate.

No VIES request is sent from here. ``RecordedVatNumberCheck`` reads the confirmed flag that is
stored on the team (``ptr_vat_number_valid``) and checks the number format of the country.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

import frappe
from frappe import _

RATE_TABLE = "PTR VAT Rate"
TEAM_VAT_NUMBER = "ptr_vat_number"
TEAM_VAT_NUMBER_VALID = "ptr_vat_number_valid"
_SEPARATORS = re.compile(r"[\s.\-]")

# Legal notes stay in English: the invoice goes to a buyer abroad.
EU_NOTE = (
	"Reverse charge: VAT to be accounted for by the recipient "
	"(Article 196, Council Directive 2006/112/EC)."
)
GB_NOTE = "Reverse charge: customer to account for VAT to HMRC."
NO_NOTE = "Reverse charge: the buyer accounts for Norwegian VAT (omvendt avgiftsplikt)."
CH_NOTE = "Reverse charge: the recipient accounts for Swiss acquisition tax (Bezugsteuer)."


@dataclass(frozen=True)
class VatRule:
	"""The VAT rule of one country: the VAT number format and the reverse charge note."""

	country: str
	scheme: str
	number_pattern: re.Pattern[str]
	reverse_charge_note: str


def _rule(country: str, scheme: str, pattern: str, note: str) -> VatRule:
	return VatRule(country, scheme, re.compile(pattern), note)


RULES = {
	rule.country: rule
	for rule in (
		_rule("France", "EU", r"FR[0-9A-Z]{2}[0-9]{9}", EU_NOTE),
		_rule("Germany", "EU", r"DE[0-9]{9}", EU_NOTE),
		_rule("Spain", "EU", r"ES[0-9A-Z][0-9]{7}[0-9A-Z]", EU_NOTE),
		_rule("Sweden", "EU", r"SE[0-9]{10}01", EU_NOTE),
		_rule("Finland", "EU", r"FI[0-9]{8}", EU_NOTE),
		_rule("United Kingdom", "GB", r"GB(?:[0-9]{9}|[0-9]{12})", GB_NOTE),
		_rule("Norway", "NO", r"NO[0-9]{9}(?:MVA)?", NO_NOTE),
		_rule("Switzerland", "CH", r"CHE[0-9]{9}(?:MWST|TVA|IVA)?", CH_NOTE),
	)
}


def normalize_vat_number(number: str | None) -> str:
	return _SEPARATORS.sub("", number or "").upper()


@dataclass(frozen=True)
class VatDecision:
	"""What the invoice shows: country, rate, reverse charge and its note."""

	country: str
	rate: float
	reverse_charge: bool = False
	note: str = ""


class VatRateTable(Protocol):
	def rate_on(self, country: str, day: date) -> float | None:
		"""The rate valid in the country on the day. None when the table has no such row."""


class VatNumberCheck(Protocol):
	def confirmed(self, rule: VatRule, team: Any) -> str | None:
		"""The normalized VAT number when it is confirmed for the rule, else None."""


class DatabaseVatRateTable:
	"""Reads the dated "PTR VAT Rate" rows of the site database."""

	def rate_on(self, country: str, day: date) -> float | None:
		rows = frappe.get_all(
			RATE_TABLE,
			filters={"country": country, "valid_from": ("<=", day)},
			fields=["rate", "valid_from"],
			order_by="valid_from desc",
			limit=1,
		)
		if not rows:
			return None
		latest = max(rows, key=lambda row: row["valid_from"])
		return frappe.utils.flt(latest["rate"])


class RecordedVatNumberCheck:
	"""Uses the confirmed flag stored on the team. It never calls VIES or another service."""

	def confirmed(self, rule: VatRule, team: Any) -> str | None:
		if not getattr(team, TEAM_VAT_NUMBER_VALID, None):
			return None
		number = normalize_vat_number(getattr(team, TEAM_VAT_NUMBER, None))
		return number if rule.number_pattern.fullmatch(number) else None


class CrossBorderVat:
	"""Decides the VAT of an invoice for a team in one of the CC-P335 markets."""

	def __init__(self, rates: VatRateTable, numbers: VatNumberCheck) -> None:
		self._rates = rates
		self._numbers = numbers

	@staticmethod
	def covers(country: str | None) -> bool:
		return country in RULES

	def decide(self, team: Any, day: date) -> VatDecision:
		rule = RULES[team.country]
		number = self._numbers.confirmed(rule, team)
		if number:
			note = f"{rule.reverse_charge_note} Buyer VAT number: {number}."
			return VatDecision(rule.country, 0, reverse_charge=True, note=note)
		rate = self._rates.rate_on(rule.country, day)
		if rate is None:
			frappe.throw(
				_(
					"No VAT rate is set for {0} on {1}. Add the rate to the VAT rate table.",
					context="press_tr",
				).format(rule.country, day.isoformat())
			)
		return VatDecision(rule.country, rate)


def cross_border_vat() -> CrossBorderVat:
	return CrossBorderVat(DatabaseVatRateTable(), RecordedVatNumberCheck())
