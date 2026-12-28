# SPDX-License-Identifier: AGPL-3.0
"""CC-P336: Canadian and Australian GST rules, and a US sales tax provider interface.

The tests call the product where Press calls it: ``Invoice.finalize_invoice`` of the "Invoice"
class built from the ``extend_doctype_class`` hook list (see test_cc_p208.py). Canadian and
Australian rates come from the dated rate table in ``press_tr/sales_tax_rates.json``. US tax comes
from a provider. No test reaches a real tax service: the site selects the fake provider with the
``press_us_sales_tax_provider`` key. All teams, addresses and amounts are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p336.py' -v
"""

import datetime
import json
import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace

from rate_stubs import Rejected, load
from test_cc_p208 import InvoiceVatCase

COUNTRIES = {
	"Canada": {"code": "ca"},
	"Australia": {"code": "au"},
	"United States": {"code": "us"},
	"Germany": {"code": "de"},
	"Türkiye": {"code": "tr"},
}


class SalesTaxCase(InvoiceVatCase):
	def setUp(self):
		super().setUp()
		self.fake.records["Country"] = COUNTRIES
		self.fake.records["Address"] = {
			"addr-on-cc-p336": {"country": "Canada", "state": "Ontario", "pincode": "M5V 0A1"},
			"addr-qc-cc-p336": {"country": "Canada", "state": "QC", "pincode": "H2X 1Y4"},
			"addr-ab-cc-p336": {"country": "Canada", "state": "Alberta", "pincode": "T2P 0A1"},
			"addr-ns-cc-p336": {"country": "Canada", "state": "Nova Scotia", "pincode": "B3H 0A1"},
			"addr-xx-cc-p336": {"country": "Canada", "state": "Atlantis", "pincode": "X0X 0X0"},
			"addr-au-cc-p336": {"country": "Australia", "state": "NSW", "pincode": "2000"},
			"addr-us-cc-p336": {
				"country": "United States",
				"state": "WA",
				"county": "Example County",
				"pincode": "98000",
			},
			"addr-us-nowhere-cc-p336": {
				"country": "United States",
				"state": "WA",
				"county": "Unknown County",
				"pincode": "98999",
			},
		}
		teams = {}
		for key, country in (
			("on", "Canada"),
			("qc", "Canada"),
			("ab", "Canada"),
			("ns", "Canada"),
			("xx", "Canada"),
			("au", "Australia"),
			("us", "United States"),
			("us-nowhere", "United States"),
		):
			teams[f"team-{key}-cc-p336"] = {
				"country": country,
				"currency": "USD",
				"billing_address": f"addr-{key}-cc-p336",
			}
		self.fake.records["Team"].update(teams)
		frappe = sys.modules["frappe"]
		frappe.conf = SimpleNamespace(press_us_sales_tax_provider="fake")
		frappe.get_attr = self.fail_get_attr

	def fail_get_attr(self, path):
		raise AssertionError(f"unexpected provider path {path}")

	def finalized(self, team, amount="100.00", **values):
		invoice = self.invoice(team, "USD", amount, **values)
		invoice.finalize_invoice()
		return invoice

	def lines(self, invoice):
		return [(line["tax"], line["rate"], line["amount"]) for line in json.loads(invoice.sales_tax_lines)]


class CcP336Test(SalesTaxCase):
	def test_cc_p336_a_ontario_buyer_invoice_shows_hst_line(self):
		invoice = self.finalized("team-on-cc-p336", period_end=datetime.date(2026, 12, 31))
		self.assertEqual(self.lines(invoice), [("HST", "13", "13.00")])
		line = json.loads(invoice.sales_tax_lines)[0]
		self.assertEqual(line["jurisdiction"], "CA-ON")
		self.assertEqual(line["source"], "press_tr.sales_tax_rates")
		self.assertEqual(invoice.sales_tax_amount, 13.0)
		self.assertEqual(invoice.amount_due_with_tax, 113.0)
		self.assertEqual(invoice.vat_amount, 0)

	def test_cc_p336_b_quebec_buyer_invoice_shows_gst_and_qst_lines(self):
		invoice = self.finalized("team-qc-cc-p336", amount="200.00")
		self.assertEqual(self.lines(invoice), [("GST", "5", "10.00"), ("QST", "9.975", "19.95")])
		self.assertEqual(invoice.sales_tax_amount, 29.95)
		self.assertEqual(invoice.amount_due_with_tax, 229.95)

	def test_cc_p336_c_us_buyer_tax_comes_from_fake_provider_with_source(self):
		invoice = self.finalized("team-us-cc-p336")
		lines = json.loads(invoice.sales_tax_lines)
		self.assertEqual(
			[(line["tax"], line["jurisdiction"], line["amount"]) for line in lines],
			[("Sales Tax", "US-WA", "6.50"), ("Sales Tax", "US-WA-EXAMPLE COUNTY", "2.00")],
		)
		self.assertEqual({line["source"] for line in lines}, {"fake_sales_tax_provider"})
		self.assertEqual(invoice.sales_tax_source, "fake_sales_tax_provider")
		self.assertEqual(invoice.amount_due_with_tax, 108.5)


class SalesTaxRulesTest(SalesTaxCase):
	def test_alberta_buyer_pays_only_gst(self):
		invoice = self.finalized("team-ab-cc-p336")
		self.assertEqual(self.lines(invoice), [("GST", "5", "5.00")])

	def test_australian_buyer_pays_gst(self):
		invoice = self.finalized("team-au-cc-p336")
		self.assertEqual(self.lines(invoice), [("GST", "10", "10.00")])
		self.assertEqual(json.loads(invoice.sales_tax_lines)[0]["jurisdiction"], "AU")

	def test_rate_table_is_dated(self):
		before = self.finalized("team-ns-cc-p336", period_end=datetime.date(2025, 3, 31))
		after = self.finalized("team-ns-cc-p336", period_end=datetime.date(2025, 4, 1))
		self.assertEqual(self.lines(before), [("HST", "15", "15.00")])
		self.assertEqual(self.lines(after), [("HST", "14", "14.00")])

	def test_unknown_province_blocks_the_invoice(self):
		with self.assertRaises(Rejected):
			self.finalized("team-xx-cc-p336")

	def test_unknown_us_county_blocks_the_invoice(self):
		with self.assertRaises(Rejected):
			self.finalized("team-us-nowhere-cc-p336")

	def test_us_invoice_without_provider_stops(self):
		sys.modules["frappe"].conf = SimpleNamespace()
		with self.assertRaisesRegex(Rejected, "no tax rate"):
			self.finalized("team-us-cc-p336")

	def test_other_countries_and_credit_invoices_get_no_sales_tax(self):
		self.fake.records["Team"]["team-de-cc-p336"] = {"country": "Germany", "currency": "EUR"}
		self.fake.records["PTR VAT Rate"] = {
			"de": {"country": "Germany", "rate": 19, "valid_from": datetime.date(2021, 1, 1)}
		}
		invoice = self.invoice("team-de-cc-p336", "EUR")
		invoice.finalize_invoice()
		self.assertEqual(invoice.vat_amount, 190)
		self.assertEqual((invoice.sales_tax_amount, invoice.sales_tax_lines), (0, None))
		credit = self.invoice("team-on-cc-p336", "USD", "100.00", payment_mode="Prepaid Credits")
		credit.finalize_invoice()
		self.assertEqual((credit.sales_tax_amount, credit.amount_due_with_tax), (0, 100.0))

	def test_turkish_vat_is_unchanged(self):
		invoice = self.invoice("team-tr-cc-p208", "TRY", "1234.50")
		invoice.finalize_invoice()
		self.assertEqual((invoice.vat_amount, invoice.sales_tax_amount), (246.9, 0))


class SalesTaxCalculatorTest(unittest.TestCase):
	def setUp(self):
		from rate_stubs import FakeFrappe

		(self.module,) = load(self, FakeFrappe(self), "press_tr.sales_tax")

	def test_provider_interface_accepts_any_conforming_provider(self):
		module = self.module

		class OneLineProvider:
			def calculate(self, request):
				return [
					module.SalesTaxLine(
						"Sales Tax", f"US-{request.region}", Decimal("1"), Decimal("1.00"), "x"
					)
				]

		calculator = module.SalesTaxCalculator(module.DatedRateTable.default(), us_provider=OneLineProvider())
		lines = calculator.lines(
			module.SalesTaxRequest("US", "OR", "", "97000", Decimal("100.00"), datetime.date(2026, 12, 26))
		)
		self.assertEqual([line.jurisdiction for line in lines], ["US-OR"])

	def test_constructor_rejects_provider_without_calculate(self):
		with self.assertRaises(TypeError):
			self.module.SalesTaxCalculator(self.module.DatedRateTable.default(), us_provider=object())


if __name__ == "__main__":
	unittest.main()
