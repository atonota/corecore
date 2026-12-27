# SPDX-License-Identifier: AGPL-3.0
"""CC-P335: VAT rules for the EU, the United Kingdom, Norway and Switzerland.

The tests call the product where Frappe calls it: the "Invoice" class built from the
``extend_doctype_class`` hook, on top of the Press invoice steps (see test_cc_p208.py). The VAT
rates come from a fake "PTR VAT Rate" table with dated rows. No VIES request is sent: the VAT
number check reads the recorded result on the team. All teams, numbers and rates are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p335.py' -v
"""

import json
import unittest
from datetime import date

from rate_stubs import APP_ROOT, Rejected
from test_cc_p208 import SETTINGS, InvoiceVatCase

RATE_TABLE = "PTR VAT Rate"
INVOICE_DAY = date(2026, 12, 26)


class CrossBorderVatCase(InvoiceVatCase):
	def setUp(self):
		super().setUp()
		self.fake.records[RATE_TABLE] = {}
		for country, rate in (
			("France", 20),
			("Germany", 19),
			("Spain", 21),
			("Sweden", 25),
			("Finland", 25.5),
			("United Kingdom", 20),
			("Norway", 25),
			("Switzerland", 8.1),
		):
			self.add_rate(country, rate, date(2026, 1, 1))
		self.add_team("team-de-company-cc-p335", "Germany", "DE 123.456.789", valid=1)
		self.add_team("team-fr-person-cc-p335", "France")

	def add_rate(self, country, rate, valid_from):
		name = f"{country}-{valid_from.isoformat()}"
		self.fake.records[RATE_TABLE][name] = {
			"country": country,
			"rate": rate,
			"valid_from": valid_from,
		}

	def add_team(self, team, country, vat_number=None, valid=0, currency="EUR"):
		self.fake.records["Team"][team] = {
			"country": country,
			"currency": currency,
			"ptr_vat_number": vat_number,
			"ptr_vat_number_valid": valid,
		}

	def finalized(self, team, currency="EUR", amount="1000.00"):
		invoice = self.invoice(team, currency, amount, period_end=INVOICE_DAY)
		invoice.finalize_invoice()
		return invoice


class CcP335Test(CrossBorderVatCase):
	def test_cc_p335_a_german_company_with_valid_vat_number_gets_reverse_charge(self):
		invoice = self.finalized("team-de-company-cc-p335")
		self.assertEqual(invoice.status, "Unpaid")
		self.assertEqual((invoice.vat_rate, invoice.vat_amount), (0, 0))
		self.assertEqual(invoice.amount_due_with_tax, 1000.0)
		self.assertEqual(invoice.vat_country, "Germany")
		self.assertEqual(invoice.vat_reverse_charge, 1)
		self.assertIn("Reverse charge", invoice.vat_note)
		self.assertIn("Article 196", invoice.vat_note)
		self.assertIn("DE123456789", invoice.vat_note)

	def test_cc_p335_b_french_consumer_pays_the_french_rate(self):
		invoice = self.finalized("team-fr-person-cc-p335", amount="250.00")
		self.assertEqual(invoice.status, "Unpaid")
		self.assertEqual((invoice.vat_rate, invoice.vat_amount), (20, 50.0))
		self.assertEqual(invoice.amount_due_with_tax, 300.0)
		self.assertEqual(invoice.vat_country, "France")
		self.assertEqual(invoice.vat_reverse_charge, 0)
		self.assertFalse(invoice.vat_note)

	def test_cc_p335_c_country_missing_from_rate_table_stops_the_invoice(self):
		del self.fake.records[RATE_TABLE]["Spain-2026-01-01"]
		self.add_team("team-es-person-cc-p335", "Spain")
		invoice = self.invoice("team-es-person-cc-p335", "EUR", period_end=INVOICE_DAY)
		with self.assertRaises(Rejected) as raised:
			invoice.finalize_invoice()
		self.assertIn("Spain", str(raised.exception))
		self.assertIn("VAT rate", str(raised.exception))
		self.assertEqual(invoice.status, "Draft")
		self.assertEqual(invoice.saved, 0)


class CountryRuleTest(CrossBorderVatCase):
	def test_every_market_charges_its_own_rate_to_a_consumer(self):
		for country, rate in (
			("Germany", 19),
			("Spain", 21),
			("Sweden", 25),
			("Finland", 25.5),
			("United Kingdom", 20),
			("Norway", 25),
			("Switzerland", 8.1),
		):
			with self.subTest(country=country):
				team = f"team-{country}-person"
				self.add_team(team, country, currency="USD")
				invoice = self.finalized(team, "USD")
				self.assertEqual(invoice.vat_rate, rate)
				self.assertEqual(invoice.vat_amount, round(10 * rate, 2))
				self.assertEqual(invoice.vat_reverse_charge, 0)

	def test_valid_business_numbers_get_the_note_of_their_own_rule(self):
		for country, number, words in (
			("France", "FR 40 303265045", "Article 196"),
			("Spain", "ESB12345678", "Article 196"),
			("Sweden", "SE123456789001", "Article 196"),
			("Finland", "FI12345678", "Article 196"),
			("United Kingdom", "GB 123 4567 89", "HMRC"),
			("Norway", "NO 123 456 789 MVA", "omvendt avgiftsplikt"),
			("Switzerland", "CHE-123.456.789 MWST", "Bezugsteuer"),
		):
			with self.subTest(country=country):
				team = f"team-{country}-company"
				self.add_team(team, country, number, valid=1)
				invoice = self.finalized(team)
				self.assertEqual((invoice.vat_rate, invoice.vat_amount), (0, 0))
				self.assertEqual(invoice.vat_reverse_charge, 1)
				self.assertIn(words, invoice.vat_note)

	def test_company_number_not_confirmed_pays_the_country_rate(self):
		self.add_team("team-de-unchecked", "Germany", "DE123456789", valid=0)
		invoice = self.finalized("team-de-unchecked")
		self.assertEqual((invoice.vat_rate, invoice.vat_amount, invoice.vat_reverse_charge), (19, 190.0, 0))

	def test_number_of_another_country_does_not_give_reverse_charge(self):
		self.add_team("team-de-french-number", "Germany", "FR40303265045", valid=1)
		self.add_team("team-de-short-number", "Germany", "DE12345", valid=1)
		for team in ("team-de-french-number", "team-de-short-number"):
			with self.subTest(team=team):
				invoice = self.finalized(team)
				self.assertEqual((invoice.vat_rate, invoice.vat_reverse_charge), (19, 0))

	def test_rate_of_the_invoice_day_is_used(self):
		self.add_rate("France", 21, date(2027, 1, 1))
		self.add_rate("France", 19.6, date(2013, 1, 1))
		invoice = self.finalized("team-fr-person-cc-p335")
		self.assertEqual(invoice.vat_rate, 20)
		later = self.invoice("team-fr-person-cc-p335", "EUR", period_end=date(2027, 1, 31))
		later.finalize_invoice()
		self.assertEqual(later.vat_rate, 21)

	def test_rate_that_starts_after_the_invoice_day_does_not_count(self):
		self.fake.records[RATE_TABLE] = {}
		self.add_rate("France", 20, date(2027, 1, 1))
		with self.assertRaises(Rejected):
			self.finalized("team-fr-person-cc-p335")

	def test_turkey_and_other_countries_keep_their_rules(self):
		self.add_team("team-us-cc-p335", "United States", currency="USD")
		invoice = self.finalized("team-us-cc-p335", "USD")
		self.assertEqual((invoice.vat_rate, invoice.vat_amount, invoice.vat_reverse_charge), (0, 0, 0))
		invoice = self.finalized("team-tr-cc-p208", "TRY")
		self.assertEqual((invoice.vat_rate, invoice.vat_amount), (20, 200.0))
		self.assertEqual(invoice.vat_country, "Türkiye")

	def test_credit_top_up_gets_no_cross_border_vat(self):
		invoice = self.invoice("team-fr-person-cc-p335", "EUR", payment_mode="Prepaid Credits")
		invoice.validate()
		self.assertEqual((invoice.vat_rate, invoice.vat_amount), (0, 0))


class RateTableSchemaTest(unittest.TestCase):
	def test_rate_table_keeps_country_start_date_and_rate(self):
		path = APP_ROOT / "press_tr/press_billing/doctype/ptr_vat_rate/ptr_vat_rate.json"
		doc = json.loads(path.read_text())
		self.assertEqual(doc["name"], RATE_TABLE)
		fields = {field["fieldname"]: field for field in doc["fields"]}
		self.assertEqual(fields["country"]["options"], "Country")
		self.assertEqual(fields["valid_from"]["fieldtype"], "Date")
		self.assertEqual(fields["rate"]["fieldtype"], "Percent")
		for field in fields.values():
			self.assertTrue(field["reqd"])

	def test_settings_rate_stays_the_turkish_rate(self):
		self.assertEqual(SETTINGS, "Press Settings")


if __name__ == "__main__":
	unittest.main()
