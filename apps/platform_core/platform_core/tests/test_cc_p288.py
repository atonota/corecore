# SPDX-License-Identifier: MIT
"""CC-P288: keep the four roles of a currency in separate tenant settings.

Expected behaviour comes from task CC-P288, the Locale component of
contracts/platform_core-shell.openapi.yaml, and the invoiceSnapshot and TaxResult
components of contracts/tax_result.openapi.json:

- CC-P288-A: the tenant sets only `transaction_currency` to `TRY`. All four currency
  roles (`transaction_currency`, `display_currency`, `settlement_currency`,
  `reporting_currency`) resolve to `TRY`.
- CC-P288-B: an invoice is issued in `EUR` while the tenant `reporting_currency` is
  `TRY`. The frozen invoice copy carries both amounts and the rate's date, computed
  through `platform_core.sdk.foreign_amount` from the rate of the invoice date.
- CC-P288-C: the rate provider has no rate for the invoice date. No reporting amount
  is written, the response carries the missing rate reason (`MISSING_EXCHANGE_RATE`),
  and today's rate is never used.

Each test builds an isolated `cc-p288` trial site with synthetic settings, an in-memory
invoice book, and a fake dated rate provider. No live exchange rate service is called.
"""

from __future__ import annotations

import datetime
import unittest
import uuid
from decimal import Decimal

from pathlib import Path
from unittest.mock import patch

from platform_core.sdk.foreign_amount import ForeignAmount, RateQuote
from platform_core.shell.contract_tests.contract_json import parse_json
from platform_core.tax_invoice import (
	MISSING_EXCHANGE_RATE_REASON,
	InMemoryInvoiceStore,
	InvoiceBook,
	InvoiceIssuer,
	InvoiceReportingConverter,
	SiteReportingCurrencyReader,
	StaticReportingCurrencyReader,
	purchase,
)
from platform_core.tests.test_cc_p247 import REAL_FRAPPE, CCP247Sandbox, _stand_ins, session_locale
from platform_core.tests.test_tax_quote import COMPONENTS, LINE_A, LINE_B, RULES, SCHEMA, validate

SCHEMA_FILE = Path(__file__).with_name("shell_contract_components.json")


def _load_shell_contract():
	import importlib
	import sys

	if REAL_FRAPPE:
		return importlib.import_module("platform_core.tests.test_shell_contract")
	with patch.dict(sys.modules, _stand_ins()):
		return importlib.import_module("platform_core.tests.test_shell_contract")


matches = _load_shell_contract().matches


def _fictional_operation_key(seed: int) -> str:
	return str(uuid.UUID(int=seed, version=4))


KEY_INVOICE_B = _fictional_operation_key(0x288B01)
KEY_INVOICE_C = _fictional_operation_key(0x288C01)
KEY_INVOICE_SAME = _fictional_operation_key(0x288D01)


class FakeDatedRateProvider:
	"""Fake rate provider answering strictly for stored dates and recording every query."""

	def __init__(self, quotes: dict[tuple[str, str, datetime.date], RateQuote]) -> None:
		self._quotes = dict(quotes)
		self.asked: list[tuple[str, str, datetime.date]] = []

	def update_quote(
		self,
		currency: str,
		base_currency: str,
		on_date: datetime.date,
		quote: RateQuote,
	) -> None:
		self._quotes[(currency, base_currency, on_date)] = quote

	def rate(
		self,
		currency: str,
		base_currency: str,
		on_date: datetime.date,
	) -> RateQuote | None:
		self.asked.append((currency, base_currency, on_date))
		return self._quotes.get((currency, base_currency, on_date))


class InMemoryTenantDefaults:
	"""In-memory TenantDefaultStore double for isolated constructor-injection tests."""

	def __init__(self, initial: dict[str, str | None] | None = None) -> None:
		self.entries: dict[str, str | None] = dict(initial or {})

	def read_default(self, key: str) -> str | None:
		return self.entries.get(key)

	def write_default(self, key: str, currency_code: str | None) -> None:
		self.entries[key] = currency_code


class CCP288TrialSite(CCP247Sandbox):
	"""Isolated cc-p288 trial site with tenant currency defaults and invoice issuance."""

	def __init__(
		self,
		suffix: str = "",
		*,
		transaction_currency: str | None = "EUR",
		display_currency: str | None = None,
		settlement_currency: str | None = None,
		reporting_currency: str | None = None,
	) -> None:
		site_name = f"cc-p288-{suffix}.test" if suffix else "cc-p288.test"
		user_email = f"trial@{site_name}"
		super().__init__(site_name, user_email, "tr-TR", "TR")
		if transaction_currency is not None:
			self.db.set_default("transaction_currency", transaction_currency)
		if display_currency is not None:
			self.db.set_default("display_currency", display_currency)
		if settlement_currency is not None:
			self.db.set_default("settlement_currency", settlement_currency)
		if reporting_currency is not None:
			self.db.set_default("reporting_currency", reporting_currency)

	def issue_invoice(
		self,
		*,
		book: InvoiceBook,
		rate_provider: FakeDatedRateProvider,
		invoice_number: str,
		issued_on: datetime.date,
		idempotency_key: str,
		currency: str | None = None,
	) -> dict:
		converter = InvoiceReportingConverter(
			rate_provider=rate_provider,
			currency_reader=SiteReportingCurrencyReader(self.frappe),
		)
		issuer = InvoiceIssuer(book=book, reporting_converter=converter)
		invoice_currency = currency or str(self.db.get_default("transaction_currency"))
		return issuer.purchase(
			[LINE_A, LINE_B],
			billing_country="ZZ",
			currency=invoice_currency,
			discount="15.00",
			rules=RULES,
			idempotency_key=idempotency_key,
			invoice_number=invoice_number,
			issued_on=issued_on,
		)


class TestCCP288TenantCurrencyRoles(unittest.TestCase):
	def setUp(self) -> None:
		self.components = parse_json(SCHEMA_FILE.read_bytes())

	def test_cc_p288_a_only_transaction_currency_try_sets_all_four_roles_to_try(self) -> None:
		trial_site = CCP288TrialSite("a", transaction_currency="TRY")
		bootstrap_payload = trial_site.open_panel()
		locale_payload = bootstrap_payload["locale"]

		self.assertEqual(locale_payload["transaction_currency"], "TRY")
		self.assertEqual(locale_payload["display_currency"], "TRY")
		self.assertEqual(locale_payload["settlement_currency"], "TRY")
		self.assertEqual(locale_payload["reporting_currency"], "TRY")
		self.assertTrue(matches(locale_payload, self.components["Locale"], self.components))

	def test_eur_trial_site_keeps_distinct_currency_roles_and_empty_fallbacks(self) -> None:
		trial_site = CCP288TrialSite(
			transaction_currency="EUR",
			display_currency="GBP",
			settlement_currency=None,
			reporting_currency="TRY",
		)
		first_locale = trial_site.open_panel()["locale"]
		self.assertEqual(first_locale["transaction_currency"], "EUR")
		self.assertEqual(first_locale["display_currency"], "GBP")
		self.assertEqual(first_locale["settlement_currency"], "EUR")
		self.assertEqual(first_locale["reporting_currency"], "TRY")
		self.assertTrue(matches(first_locale, self.components["Locale"], self.components))

		trial_site.db.set_default("display_currency", "")
		trial_site.db.set_default("settlement_currency", "   ")
		cleared_locale = trial_site.open_panel()["locale"]
		self.assertEqual(cleared_locale["display_currency"], "EUR")
		self.assertEqual(cleared_locale["settlement_currency"], "EUR")
		self.assertEqual(cleared_locale["reporting_currency"], "TRY")

	def test_constructor_injected_currency_resolver_reads_and_validates_roles(self) -> None:
		store = InMemoryTenantDefaults({"transaction_currency": "eur", "reporting_currency": "try"})
		resolver = session_locale.TenantCurrencyResolver(
			store=store,
			market_currencies={"TR": "TRY"},
		)
		resolved = resolver.resolve(market="TR")
		self.assertEqual(
			resolved.to_dict(),
			{
				"transaction_currency": "EUR",
				"display_currency": "EUR",
				"settlement_currency": "EUR",
				"reporting_currency": "TRY",
			},
		)

		resolver.set_currency_role("settlement_currency", "usd")
		self.assertEqual(resolver.resolve().settlement_currency, "USD")
		resolver.set_currency_role("settlement_currency", "")
		self.assertEqual(resolver.resolve().settlement_currency, "EUR")

		trial_site = CCP288TrialSite("invalid", transaction_currency="EUR")
		with patch.object(session_locale, "frappe", trial_site.frappe):
			session_locale.set_tenant_currency("display_currency", "TRY")
			self.assertEqual(trial_site.db.get_default("display_currency"), "TRY")
			with self.assertRaises(Exception):
				session_locale.set_tenant_currency("unknown_currency", "TRY")
			with self.assertRaises(Exception):
				session_locale.set_tenant_currency("reporting_currency", "EURO")

		static_reader = StaticReportingCurrencyReader(None)
		self.assertEqual(static_reader.reporting_currency(transaction_currency="EUR"), "EUR")
		configured_reader = StaticReportingCurrencyReader("try")
		self.assertEqual(configured_reader.reporting_currency(transaction_currency="EUR"), "TRY")


class TestCCP288InvoiceReportingAmount(unittest.TestCase):
	def test_cc_p288_b_eur_invoice_with_try_reporting_currency_carries_both_amounts_and_rate_date(
		self,
	) -> None:
		issued_on = datetime.date(2026, 11, 27)
		trial_site = CCP288TrialSite(
			"b",
			transaction_currency="EUR",
			reporting_currency="TRY",
		)
		rate_provider = FakeDatedRateProvider(
			{
				("EUR", "TRY", issued_on): RateQuote(
					Decimal("36.50"),
					issued_on,
					"fake-provider-2026-11-27",
				)
			}
		)
		book = InvoiceBook(InMemoryInvoiceStore())

		receipt = trial_site.issue_invoice(
			book=book,
			rate_provider=rate_provider,
			invoice_number="INV-CCP288-B",
			issued_on=issued_on,
			idempotency_key=KEY_INVOICE_B,
		)
		validate(receipt, SCHEMA)

		opened_invoice = book.open("INV-CCP288-B")
		validate(opened_invoice, COMPONENTS["invoiceSnapshot"])

		self.assertEqual(rate_provider.asked, [("EUR", "TRY", issued_on)])
		self.assertEqual(opened_invoice["currency"], "EUR")
		self.assertEqual(opened_invoice["totals"]["gross"], {"value": "153.00", "currency": "EUR"})
		self.assertEqual(opened_invoice["reporting_currency"], "TRY")
		self.assertIsNone(opened_invoice["reporting_reason_code"])
		self.assertIsNone(receipt["reporting_reason_code"])

		reporting_amount = opened_invoice["reporting_amount"]
		self.assertIsNotNone(reporting_amount)
		self.assertEqual(reporting_amount["amount"], "153.00")
		self.assertEqual(reporting_amount["currency"], "EUR")
		self.assertEqual(reporting_amount["base_currency"], "TRY")
		self.assertEqual(reporting_amount["rate"], "36.50")
		self.assertEqual(reporting_amount["rate_date"], "2026-11-27")
		self.assertEqual(reporting_amount["source"], "fake-provider-2026-11-27")
		self.assertEqual(reporting_amount["base_amount"], "5584.5000")
		self.assertEqual(receipt["reporting_amount"], reporting_amount)

		# Later provider rate changes never mutate the frozen invoice snapshot.
		rate_provider.update_quote(
			"EUR",
			"TRY",
			issued_on,
			RateQuote(Decimal("49.00"), issued_on, "changed-later"),
		)
		reopened = book.open("INV-CCP288-B")
		restored_foreign = ForeignAmount.from_dict(reopened["reporting_amount"])
		self.assertEqual(restored_foreign.base_amount, Decimal("5584.5000"))
		self.assertEqual(restored_foreign.rate_date, issued_on)
		self.assertEqual(restored_foreign.recalculate(), Decimal("5584.5000"))

	def test_cc_p288_c_missing_rate_for_invoice_day_writes_no_reporting_amount_and_never_uses_today(
		self,
	) -> None:
		issued_on = datetime.date(2026, 12, 20)
		previous_day = datetime.date(2026, 12, 19)
		current_day = datetime.date.today()
		if current_day == issued_on:
			current_day = issued_on + datetime.timedelta(days=6)
		trial_site = CCP288TrialSite(
			"c",
			transaction_currency="EUR",
			reporting_currency="TRY",
		)
		rate_provider = FakeDatedRateProvider(
			{
				("EUR", "TRY", previous_day): RateQuote(
					Decimal("36.40"),
					previous_day,
					"fake-previous-day",
				),
				("EUR", "TRY", current_day): RateQuote(
					Decimal("38.20"),
					current_day,
					"fake-today",
				),
			}
		)
		book = InvoiceBook(InMemoryInvoiceStore())

		receipt = trial_site.issue_invoice(
			book=book,
			rate_provider=rate_provider,
			invoice_number="INV-CCP288-C",
			issued_on=issued_on,
			idempotency_key=KEY_INVOICE_C,
		)
		validate(receipt, SCHEMA)

		opened_invoice = book.open("INV-CCP288-C")
		validate(opened_invoice, COMPONENTS["invoiceSnapshot"])

		self.assertEqual(rate_provider.asked, [("EUR", "TRY", issued_on)])
		self.assertEqual(opened_invoice["currency"], "EUR")
		self.assertEqual(opened_invoice["totals"]["gross"], {"value": "153.00", "currency": "EUR"})
		self.assertEqual(opened_invoice["reporting_currency"], "TRY")
		self.assertIsNone(opened_invoice["reporting_amount"])
		self.assertIsNone(receipt["reporting_amount"])
		self.assertEqual(receipt["reporting_reason_code"], MISSING_EXCHANGE_RATE_REASON)
		self.assertEqual(opened_invoice["reporting_reason_code"], MISSING_EXCHANGE_RATE_REASON)

	def test_purchase_helper_falls_back_to_transaction_currency_without_provider_lookup(self) -> None:
		issued_on = datetime.date(2026, 11, 27)
		rate_provider = FakeDatedRateProvider({})
		book = InvoiceBook(InMemoryInvoiceStore())

		receipt = purchase(
			[LINE_A, LINE_B],
			billing_country="ZZ",
			currency="EUR",
			discount="15.00",
			rules=RULES,
			idempotency_key=KEY_INVOICE_SAME,
			invoice_number="INV-CCP288-SAME",
			issued_on=issued_on,
			book=book,
			rate_provider=rate_provider,
		)
		validate(receipt, SCHEMA)
		self.assertEqual(rate_provider.asked, [])
		self.assertEqual(receipt["invoice"]["reporting_currency"], "EUR")
		self.assertEqual(receipt["invoice"]["reporting_amount"]["base_amount"], "153.00")
		self.assertEqual(receipt["invoice"]["reporting_amount"]["rate_date"], "2026-11-27")
		self.assertIsNone(receipt["invoice"]["reporting_reason_code"])


if __name__ == "__main__":
	unittest.main()
