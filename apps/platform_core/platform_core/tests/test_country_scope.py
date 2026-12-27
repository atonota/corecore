# SPDX-License-Identifier: MIT
"""The user's country decides the formats, and a private country code stays inside (D-20)."""

import frappe
from frappe.tests import IntegrationTestCase

from platform_core import billing_identity, market_gate, sanctions_screening, tax_invoice, tax_quote
from platform_core.config import pdf_locale
from platform_core.identity import parental_consent
from platform_core.privacy import data_protection
from platform_core.sdk.region_catalogue import site_catalogue
from platform_core.shell.session_locale import (
	SessionRegionReader,
	country_format_table,
	get_locale,
	user_decimal_mark,
)

SCOPE = "AR AU BR CA CN CY DE FR GB ID IN IT JP KR MX QN RU SA TR US ZA".split()


class TestCountryScope(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.user = frappe.session.user
		self.addCleanup(
			frappe.db.set_value,
			"User",
			self.user,
			"language",
			frappe.db.get_value("User", self.user, "language"),
		)
		self.addCleanup(
			frappe.db.set_default, "country", frappe.db.get_default("country", self.user), self.user
		)

	def formats(self, language, country):
		frappe.db.set_value("User", self.user, "language", language)
		frappe.db.set_default("country", country, self.user)
		return get_locale(self.user)

	def test_every_country_gives_its_own_formats_in_both_languages(self):
		table = country_format_table()
		self.assertEqual(sorted(table), SCOPE)
		for country in SCOPE:
			for language in ("en", "tr"):
				with self.subTest(country=country, language=language):
					self.assertEqual(self.formats(language, country)["formats"], table[country])

	def test_language_does_not_change_the_formats_of_a_country(self):
		locale = self.formats("tr", "US")
		self.assertEqual(locale["language"], "tr")
		self.assertEqual(locale["formats"]["date_format"], "mm/dd/yyyy")
		self.assertEqual(locale["formats"]["paper_size"], "Letter")
		self.assertEqual(self.formats("en-US", "TR")["formats"]["number_format"], "#.###,##")

	def test_exported_file_uses_the_decimal_mark_of_the_country(self):
		for country, row in country_format_table().items():
			with self.subTest(country):
				self.formats("tr-TR", country)
				mark = user_decimal_mark(self.user)
				self.assertIn(f"{mark}##", row["number_format"][-3:])

	def test_exported_file_follows_a_closed_language_with_a_region(self):
		for stored in ("pt-BR", "id-ID", "it-IT", "fr-CA", "fr-CH", "es-MX"):
			with self.subTest(stored):
				number_format = self.formats(stored, None)["formats"]["number_format"]
				self.assertIn(f"{user_decimal_mark(self.user)}##", number_format[-3:])

	def test_country_name_of_frappe_works_too(self):
		self.assertEqual(self.formats("en", "Japan")["formats"]["currency"], "JPY")

	def test_closed_language_keeps_the_formats_of_its_region(self):
		locale = self.formats("ko-KR", None)
		self.assertIn(locale["language"], ("en", "tr"))
		self.assertEqual(locale["formats"]["currency"], "KRW")
		for stored, expected in (
			("de", "de-DE"),
			("de-CH", "de-CH"),
			("sv-SE", "sv-SE"),
			("fr-CA", "fr-CA"),
			("de-AT", "de-DE"),
		):
			with self.subTest(stored):
				self.assertEqual(self.formats(stored, None)["formats"]["locale"], expected)

	def test_known_country_wins_over_a_closed_language(self):
		self.assertEqual(self.formats("de", "US")["formats"]["currency"], "USD")

	def test_unknown_country_uses_the_language(self):
		self.assertEqual(self.formats("tr", None)["formats"]["locale"], "tr-TR")
		self.assertEqual(self.formats("en-US", "AE")["formats"]["locale"], "en-US")

	def test_mexico_prints_on_letter_paper_like_its_formats(self):
		for country, row in country_format_table().items():
			with self.subTest(country):
				self.assertEqual(country in pdf_locale.LETTER_REGIONS, row["paper_size"] == "Letter")

	def test_northern_cyprus_is_not_an_iso_code(self):
		country = site_catalogue().country("QN")
		self.assertEqual(country["standard"], "ISO 3166-1 user-assigned")
		self.assertEqual(site_catalogue().country("CY")["standard"], "ISO 3166-1")
		self.assertEqual(frappe._(country["name"], lang="tr"), "Kuzey Kıbrıs")  # noqa: RUF001

	def test_private_code_never_reaches_an_invoice_or_a_tax_service(self):
		address = {"billing_country": "QN", "line1": "Street 1", "city": "City"}
		errors = billing_identity.BillingAddressValidator().validate_address(address)
		self.assertEqual([error["field"] for error in errors], ["billing_address.billing_country"])
		with self.assertRaises(billing_identity.BillingIdentityError):
			billing_identity.AddressFormatReadService().read_format("QN")
		with self.assertRaisesRegex(ValueError, "private country code"):
			tax_quote.quote([], billing_country="qn", currency="TRY", discount=None, rules=None)

	def test_every_way_out_refuses_the_private_code(self):
		calls = []
		with self.assertRaisesRegex(ValueError, "private country code"):
			billing_identity.check_tax_id("QN", "123", lambda *args: calls.append(args))
		with self.assertRaisesRegex(ValueError, "private country code"):
			market_gate.create_in_open_market("ToDo", {"description": "x"}, "TR", billing_country="QN")
		for billing, payment in (("QN", "TR"), ("TR", "QN")):
			with self.subTest(billing=billing, payment=payment):
				with self.assertRaisesRegex(ValueError, "private country code"):
					tax_invoice.purchase(
						[],
						billing_country=billing,
						payment_country=payment,
						currency="TRY",
						discount=None,
						rules=None,
						idempotency_key="5f0c1f0e-6a55-4a7e-9d7c-3f1f6d0c2a11",
						invoice_number="T-1",
						issued_on=frappe.utils.getdate(),
					)
				gate = sanctions_screening.SanctionsScreeningGate.from_settings()
				with self.assertRaises(sanctions_screening.ScreeningInputError):
					gate.require_clear(
						sanctions_screening.SanctionsScreeningInput(
							billing_country=billing, organization_name="Example", payment_country=payment
						)
					)
		self.assertEqual(calls, [])

	def test_phone_numbers_of_northern_cyprus_are_plus_90_numbers(self):
		frappe.db.set_default("country", "QN", self.user)
		self.assertEqual(SessionRegionReader().region_for(self.user), "TR")

	def test_enforced_consent_age_is_never_below_the_law(self):
		policy = parental_consent.DigitalConsentAgePolicy()
		for country in SCOPE:
			with self.subTest(country):
				law_age = data_protection.rule_for_country(country)["consent_age"]
				self.assertGreaterEqual(policy.rule_for(country).minimum_age, law_age or 0)

	def test_every_country_has_a_data_protection_rule(self):
		for country in SCOPE:
			with self.subTest(country):
				rule = data_protection.rule_for_country(country)
				self.assertEqual(rule["review"], "pending_legal_review")
				self.assertGreater(rule["retention_days"], 0)
		self.assertIsNone(data_protection.rule_for_country("JP")["consent_age"])
