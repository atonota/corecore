# SPDX-License-Identifier: AGPL-3.0
"""CC-P336: Canadian and Australian GST lines, and US sales tax from a provider.

Canada and Australia use the dated rate table in ``sales_tax_rates.json``. A row applies from its
``valid_from`` day until a later row for the same country, region and tax. Ontario gets one HST
line. Quebec gets a GST line and a separate QST line. Australia gets one GST line.

US sales tax changes by state and county, so it comes from a ``SalesTaxProvider``. The site picks
the provider with the ``press_us_sales_tax_provider`` key of its configuration:

- ``"fake"`` selects ``FakeSalesTaxProvider``. Its rates are invented. Use it only on test sites.
- A dotted path selects a provider class from an installed app. The class needs no arguments.
- No key adds no US line. ``press_tr.country_tax`` then stops the final invoice.

Each invoice line names its source, so the reader sees where the tax came from. A tax that cannot
be worked out stops the invoice. It is never written as zero. US threshold (nexus) tracking is out
of scope.

``InvoiceSalesTax`` extends the "Invoice" class through ``extend_doctype_class``, after the Turkish
VAT step. It uses the same early returns as Press's own tax step.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import ClassVar, Protocol

import frappe
from frappe import _

CENT = Decimal("0.01")
RATE_FILE = Path(__file__).with_name("sales_tax_rates.json")
PROVIDER_KEY = "press_us_sales_tax_provider"
FAKE_PROVIDER = "fake"
TABLE_COUNTRIES = ("CA", "AU")
PROVIDER_COUNTRIES = ("US",)

CANADIAN_REGIONS = {
	"ALBERTA": "AB",
	"BRITISH COLUMBIA": "BC",
	"MANITOBA": "MB",
	"NEW BRUNSWICK": "NB",
	"NEWFOUNDLAND AND LABRADOR": "NL",
	"NOVA SCOTIA": "NS",
	"NORTHWEST TERRITORIES": "NT",
	"NUNAVUT": "NU",
	"ONTARIO": "ON",
	"PRINCE EDWARD ISLAND": "PE",
	"QUEBEC": "QC",
	"QUÉBEC": "QC",
	"SASKATCHEWAN": "SK",
	"YUKON": "YT",
}


class SalesTaxError(Exception):
	"""The tax of the invoice cannot be worked out, so the invoice must not be finalized."""


class UnknownTaxRegionError(SalesTaxError):
	pass


class ProviderNotConfiguredError(SalesTaxError):
	pass


class SalesTaxUnavailableError(SalesTaxError):
	pass


@dataclass(frozen=True, slots=True)
class SalesTaxRequest:
	country: str
	region: str
	county: str
	postal_code: str
	amount: Decimal
	on_date: datetime.date


@dataclass(frozen=True, slots=True)
class SalesTaxLine:
	tax: str
	jurisdiction: str
	rate: Decimal
	amount: Decimal
	source: str

	def to_dict(self) -> dict[str, str]:
		return {
			"tax": self.tax,
			"jurisdiction": self.jurisdiction,
			"rate": format(self.rate.normalize(), "f"),
			"amount": str(self.amount.quantize(CENT)),
			"source": self.source,
		}


class SalesTaxProvider(Protocol):
	"""Works out US sales tax lines for one buyer address. Raises SalesTaxError when it cannot."""

	def calculate(self, request: SalesTaxRequest) -> Sequence[SalesTaxLine]: ...


@dataclass(frozen=True, slots=True)
class DatedRate:
	country: str
	region: str
	tax: str
	rate: Decimal
	valid_from: datetime.date


def _tax_amount(amount: Decimal, rate: Decimal) -> Decimal:
	return (amount * rate / 100).quantize(CENT, rounding=ROUND_HALF_EVEN)


class DatedRateTable:
	"""Rates that change on a known day. Each lookup picks the rows in effect on that day."""

	def __init__(self, rates: Iterable[DatedRate], source: str) -> None:
		self._rates = tuple(rates)
		self.source = source

	@classmethod
	def from_mapping(cls, table: Mapping) -> DatedRateTable:
		rates = [
			DatedRate(
				country=row["country"].upper(),
				region=row["region"].upper(),
				tax=row["tax"],
				rate=Decimal(row["rate"]),
				valid_from=datetime.date.fromisoformat(row["valid_from"]),
			)
			for row in table["rates"]
		]
		return cls(rates, source=table["source"])

	@classmethod
	def default(cls) -> DatedRateTable:
		return cls.from_mapping(json.loads(RATE_FILE.read_text(encoding="utf-8")))

	def covers(self, country: str) -> bool:
		return any(rate.country == country for rate in self._rates)

	def rates_on(self, country: str, region: str, on_date: datetime.date) -> list[DatedRate]:
		rows = [rate for rate in self._rates if rate.country == country and rate.region in (region, "")]
		chosen: dict[str, DatedRate] = {}
		for rate in rows:
			if rate.valid_from > on_date:
				continue
			known = chosen.get(rate.tax)
			if known is None or rate.valid_from > known.valid_from:
				chosen[rate.tax] = rate
		if not chosen:
			raise UnknownTaxRegionError(f"no tax rate for {country}-{region or '*'} on {on_date}")
		order = list(dict.fromkeys(rate.tax for rate in rows))
		return sorted(chosen.values(), key=lambda rate: order.index(rate.tax))


class FakeSalesTaxProvider:
	"""US sales tax with invented, dated rates. For tests and test sites only; it calls no service."""

	SOURCE = "fake_sales_tax_provider"
	STATE_RATES: ClassVar[dict[str, tuple[tuple[datetime.date, Decimal], ...]]] = {
		"WA": ((datetime.date(2009, 4, 1), Decimal("6.5")),)
	}
	COUNTY_RATES: ClassVar[dict[tuple[str, str], tuple[tuple[datetime.date, Decimal], ...]]] = {
		("WA", "EXAMPLE COUNTY"): ((datetime.date(2020, 1, 1), Decimal("2")),)
	}

	@staticmethod
	def _rate_on(history: Sequence[tuple[datetime.date, Decimal]], on_date: datetime.date) -> Decimal | None:
		rates = [rate for valid_from, rate in history if valid_from <= on_date]
		return rates[-1] if rates else None

	def calculate(self, request: SalesTaxRequest) -> list[SalesTaxLine]:
		state, county = request.region.upper(), request.county.strip().upper()
		state_rate = self._rate_on(self.STATE_RATES.get(state, ()), request.on_date)
		county_rate = self._rate_on(self.COUNTY_RATES.get((state, county), ()), request.on_date)
		if state_rate is None or county_rate is None:
			raise SalesTaxUnavailableError(f"fake provider has no rate for US-{state}-{county}")
		return [
			SalesTaxLine(
				"Sales Tax", f"US-{state}", state_rate, _tax_amount(request.amount, state_rate), self.SOURCE
			),
			SalesTaxLine(
				"Sales Tax",
				f"US-{state}-{county}",
				county_rate,
				_tax_amount(request.amount, county_rate),
				self.SOURCE,
			),
		]


class SalesTaxCalculator:
	"""Returns the tax lines of a buyer: from the rate table, or from the US provider."""

	def __init__(self, rate_table: DatedRateTable, us_provider: SalesTaxProvider | None = None) -> None:
		if us_provider is not None and not callable(getattr(us_provider, "calculate", None)):
			raise TypeError("SalesTaxCalculator requires a us_provider with calculate().")
		self._table = rate_table
		self._us_provider = us_provider

	def applies(self, country: str) -> bool:
		if country in PROVIDER_COUNTRIES:
			return self._us_provider is not None
		return country in TABLE_COUNTRIES and self._table.covers(country)

	def lines(self, request: SalesTaxRequest) -> list[SalesTaxLine]:
		if request.country in PROVIDER_COUNTRIES:
			if self._us_provider is None:
				raise ProviderNotConfiguredError("no US sales tax provider is configured")
			return list(self._us_provider.calculate(request))
		if request.country not in TABLE_COUNTRIES:
			return []
		region = normalize_region(request.country, request.region)
		jurisdiction = f"{request.country}-{region}" if region else request.country
		return [
			SalesTaxLine(
				rate.tax,
				jurisdiction if rate.region else request.country,
				rate.rate,
				_tax_amount(request.amount, rate.rate),
				self._table.source,
			)
			for rate in self._table.rates_on(request.country, region, request.on_date)
		]


def normalize_region(country: str, region: str | None) -> str:
	cleaned = (region or "").strip().upper()
	if country == "CA":
		code = CANADIAN_REGIONS.get(cleaned, cleaned)
		if code not in CANADIAN_REGIONS.values():
			raise UnknownTaxRegionError(f"unknown Canadian province or territory {region!r}")
		return code
	if country == "AU":
		return ""
	return cleaned


def configured_us_provider() -> SalesTaxProvider | None:
	conf = getattr(frappe, "conf", None)
	name = getattr(conf, PROVIDER_KEY, None) if conf is not None else None
	if not name:
		return None
	if name == FAKE_PROVIDER:
		return FakeSalesTaxProvider()
	return frappe.get_attr(name)()


class InvoiceSalesTax:
	def apply_taxes_if_applicable(self):
		super().apply_taxes_if_applicable()
		self.sales_tax_amount = 0
		self.sales_tax_lines = None
		self.sales_tax_source = None
		if self.payment_mode == "Prepaid Credits" or self.type != "Subscription":
			return
		if self.get("vat_base"):
			# Issued with Turkish VAT before the team moved here. It gets no second tax.
			return
		country = self._sales_tax_country()
		if not country:
			return
		calculator = SalesTaxCalculator(DatedRateTable.default(), us_provider=configured_us_provider())
		if not calculator.applies(country):
			return
		address = self._sales_tax_address()
		request = SalesTaxRequest(
			country=country,
			region=address.get("state") or "",
			county=address.get("county") or "",
			postal_code=address.get("pincode") or "",
			amount=Decimal(str(frappe.utils.flt(self.amount_due, 2))),
			on_date=frappe.utils.getdate(self.get("period_end")),
		)
		try:
			lines = calculator.lines(request)
		except SalesTaxError:
			frappe.throw(
				_(
					"The sales tax of this invoice cannot be worked out. Check the billing address.",
					context="press_tr",
				)
			)
		if not lines:
			return
		total = sum((line.amount for line in lines), Decimal(0))
		self.sales_tax_lines = json.dumps([line.to_dict() for line in lines], ensure_ascii=False)
		self.sales_tax_source = ", ".join(dict.fromkeys(line.source for line in lines))
		self.sales_tax_amount = float(total)
		self.amount_due_with_tax = frappe.utils.flt(self.amount_due_with_tax + float(total), 2)

	def _sales_tax_country(self) -> str:
		country = frappe.db.get_value("Team", self.team, "country")
		if not country:
			return ""
		code = frappe.db.get_value("Country", country, "code")
		return (code or "").upper()

	def _sales_tax_address(self) -> dict[str, str]:
		address = frappe.db.get_value("Team", self.team, "billing_address")
		if not address:
			return {}
		row = frappe.db.get_value("Address", address, ["state", "county", "pincode"], as_dict=True)
		if not row:
			return {}
		return {field: getattr(row, field, None) or "" for field in ("state", "county", "pincode")}
