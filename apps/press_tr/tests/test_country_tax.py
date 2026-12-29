# SPDX-License-Identifier: AGPL-3.0
"""An invoice never leaves with a silent zero tax, and an unapproved rate is never charged.

The tests call ``Invoice.finalize_invoice`` of the class built from the ``extend_doctype_class``
hook list (see test_cc_p208.py). All teams and amounts are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_country_tax.py' -v
"""

import datetime
import json
import sys
import unittest
from types import SimpleNamespace

from rate_stubs import APP_ROOT, Rejected
from test_cc_p208 import InvoiceVatCase

REGISTER = json.loads((APP_ROOT / "press_tr" / "country_tax_register.json").read_text(encoding="utf-8"))
OPEN_MARKETS = APP_ROOT.parent / "platform_core" / "platform_core" / "config" / "open_markets.json"
COUNTRIES = {
	"Japan": "jp",
	"Brazil": "br",
	"India": "in",
	"Egypt": "eg",
	"United States": "us",
	"Türkiye": "tr",
	"Turkey": "tr",
}


class CountryTaxCase(InvoiceVatCase):
	def setUp(self):
		super().setUp()
		self.fake.records["Country"] = {name: {"code": code} for name, code in COUNTRIES.items()}
		for name in COUNTRIES:
			self.fake.records["Team"][f"team-{name}"] = {"country": name, "currency": "USD"}

	def stopped(self, team, message, **values):
		invoice = self.invoice(team, "USD", **values)
		with self.assertRaisesRegex(Rejected, message):
			invoice.finalize_invoice()
		self.assertEqual((invoice.status, invoice.saved), ("Draft", 0))

	def test_country_without_an_approved_rate_stops_the_invoice(self):
		self.stopped("team-Japan", "waits for approval")
		for country in ("Brazil", "United States", "India", "Egypt"):
			with self.subTest(country):
				self.stopped(f"team-{country}", "no tax rate")

	def test_team_without_a_country_stops_the_invoice(self):
		self.fake.records["Team"]["team-none"] = {"country": None, "currency": "USD"}
		self.stopped("team-none", "no tax rate")

	def test_draft_keeps_collecting_usage(self):
		invoice = self.invoice("team-Japan", "USD")
		invoice.save()
		self.assertEqual((invoice.status, invoice.amount_due_with_tax), ("Draft", 1000))

	def test_zero_amount_top_up_and_paid_invoice_are_not_stopped(self):
		self.invoice("team-Japan", "USD", amount="0").finalize_invoice()
		self.invoice("team-Japan", "USD", type="Prepaid Credits").finalize_invoice()
		self.invoice("team-Japan", "USD", status="Paid", docstatus=1).finalize_invoice()

	def test_paying_from_the_credit_balance_does_not_avoid_the_stop(self):
		self.stopped("team-Japan", "waits for approval", payment_mode="Prepaid Credits")
		self.stopped("team-United States", "no tax rate", payment_mode="Prepaid Credits")

	def test_covered_country_keeps_its_credit_balance_rule(self):
		self.fake.records["Team"]["team-Germany"] = {"country": "Germany", "currency": "EUR"}
		self.fake.records["PTR VAT Rate"] = {}
		self.stopped("team-Germany", "No VAT rate is set", payment_mode="Prepaid Credits")
		self.fake.records["PTR VAT Rate"]["de"] = {
			"country": "Germany",
			"rate": 19,
			"valid_from": datetime.date(2021, 1, 1),
		}
		invoice = self.invoice("team-Germany", "EUR", payment_mode="Prepaid Credits")
		invoice.finalize_invoice()
		self.assertEqual((invoice.status, invoice.vat_amount), ("Unpaid", 0))

	def test_zero_rate_of_a_vat_country_stops_the_invoice(self):
		self.fake.records["Team"]["team-Germany"] = {"country": "Germany", "currency": "EUR"}
		self.fake.records["PTR VAT Rate"] = {
			"zero": {"country": "Germany", "rate": 0, "valid_from": datetime.date(2020, 1, 1)}
		}
		self.stopped("team-Germany", "no tax rate|waits for approval")

	def test_provider_without_an_answer_stops_the_invoice(self):
		class SilentProvider:
			def calculate(self, request):
				return []

		frappe = sys.modules["frappe"]
		frappe.conf = SimpleNamespace(press_us_sales_tax_provider="example.SilentProvider")
		frappe.get_attr = lambda path: SilentProvider
		self.stopped("team-United States", "no tax rate")

	def test_press_still_taxes_indian_rupee_invoices(self):
		invoice = self.invoice("team-India", "INR")
		invoice.finalize_invoice()
		self.assertEqual((invoice.status, invoice.gst), ("Unpaid", 180))

	def test_issued_turkish_invoice_keeps_only_its_vat_after_the_team_moves(self):
		team = "team-tr-cc-p208"
		for country in ("Australia", "Nauru"):
			with self.subTest(country=country):
				self.fake.records["Team"][team]["country"] = "Türkiye"
				invoice = self.invoice(team, "TRY", "1000.00")
				invoice.finalize_invoice()
				self.fake.records["Team"][team]["country"] = country
				invoice.finalize_invoice()
				self.assertEqual((invoice.vat_amount, invoice.amount_due_with_tax), (200.0, 1200.0))
				self.assertEqual(invoice.sales_tax_amount, 0)

	def test_turkish_invoices_have_vat_in_every_currency(self):
		for team in ("team-tr-cc-p208", "team-old-tr-cc-p208"):
			with self.subTest(team):
				invoice = self.invoice(team, "TRY")
				invoice.finalize_invoice()
				self.assertEqual((invoice.vat_rate, invoice.vat_amount), (20, 200))
				self.assertEqual((invoice.status, invoice.amount_due_with_tax), ("Unpaid", 1200))
		invoice = self.invoice("team-Türkiye", "USD")
		invoice.finalize_invoice()
		self.assertEqual((invoice.status, invoice.amount_due_with_tax), ("Unpaid", 1200))


class RegisterTest(unittest.TestCase):
	def test_every_row_waits_for_approval_and_names_its_source(self):
		for row in REGISTER["rates"]:
			with self.subTest(row["country"]):
				self.assertEqual(row["review"], "pending_legal_review")
				self.assertTrue(row["source_url"].startswith("https://"))
				datetime.date.fromisoformat(row["checked_on"])
				if row["rate"] is None:
					self.assertTrue(row["missing_reason"])
				else:
					self.assertGreater(float(row["rate"]), 0)
					datetime.date.fromisoformat(row["valid_from"])

	def test_scope_is_complete_and_countries_without_one_rate_are_empty(self):
		rates = {row["country"]: row["rate"] for row in REGISTER["rates"]}
		self.assertEqual(len(rates), len(REGISTER["rates"]))
		self.assertEqual(sorted(rates), "AR BR CN CY DE FR GB ID IN IT JP KR MX QN RU SA TR US ZA".split())
		self.assertEqual(sorted(c for c, rate in rates.items() if rate is None), "BR CN ID IN US".split())

	def test_unapproved_countries_are_not_in_the_charging_table(self):
		charged = json.loads((APP_ROOT / "press_tr" / "sales_tax_rates.json").read_text(encoding="utf-8"))
		self.assertEqual({row["country"] for row in charged["rates"]}, {"CA", "AU"})

	def test_only_turkey_is_open_for_sale(self):
		self.assertEqual(json.loads(OPEN_MARKETS.read_text(encoding="utf-8"))["open_markets"], ["TR"])


if __name__ == "__main__":
	unittest.main()
