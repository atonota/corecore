# SPDX-License-Identifier: MIT
"""The user's country decides the formats, and a private country code stays inside (D-20)."""

import frappe
from frappe.tests import IntegrationTestCase

from platform_core import billing_identity, tax_quote
from platform_core.config import pdf_locale
from platform_core.privacy import data_protection
from platform_core.sdk.region_catalogue import site_catalogue
from platform_core.shell.session_locale import country_format_table, get_locale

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

	def test_country_name_of_frappe_works_too(self):
		self.assertEqual(self.formats("en", "Japan")["formats"]["currency"], "JPY")

	def test_closed_language_keeps_the_formats_of_its_region(self):
		locale = self.formats("ko-KR", None)
		self.assertIn(locale["language"], ("en", "tr"))
		self.assertEqual(locale["formats"]["currency"], "KRW")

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

	def test_every_country_has_a_data_protection_rule(self):
		for country in SCOPE:
			with self.subTest(country):
				rule = data_protection.rule_for_country(country)
				self.assertEqual(rule["review"], "pending_legal_review")
				self.assertGreater(rule["retention_days"], 0)
		self.assertIsNone(data_protection.rule_for_country("JP")["consent_age"])
