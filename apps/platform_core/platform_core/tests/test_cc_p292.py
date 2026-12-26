# SPDX-License-Identifier: MIT
"""Exercise withholding through pricing and frozen invoices with an isolated rule table."""

import unittest
from copy import deepcopy
from datetime import date

from platform_core.tax_invoice import InMemoryInvoiceStore, InvoiceBook, PurchaseBlockedError, purchase
from platform_core.tax_quote import quote
from platform_core.tests.test_tax_quote import SCHEMA, validate


class TestWithholding(unittest.TestCase):
	def setUp(self):
		self.book = InvoiceBook(InMemoryInvoiceStore())
		self.rule = {"status": "calculated", "reason": "TAX_STANDARD_RATE", "rate": "20"}
		self.options = {
			"lines": [{"line_id": "A", "net": "100.00", "tax_class": "sample"}],
			"billing_country": "TR",
			"currency": "TRY",
			"discount": "0",
			"rules": {"TR": {"sample": self.rule}},
			"buyer_tax_id": "sample-buyer",
		}

	def issue(self, number):
		return purchase(
			**self.options,
			book=self.book,
			invoice_number=number,
			issued_on=date(2026, 12, 26),
			idempotency_key="3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b",
		)

	def test_vat_split_is_frozen_with_the_invoice(self):
		self.rule["withholding"] = {"kind": "vat", "rate": "0.5"}
		purchase_record = self.issue("new")
		validate(purchase_record, SCHEMA)
		split = purchase_record["lines"][0]["withholding"]
		self.assertEqual(split["seller_tax"]["value"], "10.00")
		self.assertEqual(split["buyer_tax"]["value"], "10.00")
		self.assertEqual(split["payable"]["value"], "110.00")
		self.rule["withholding"]["rate"] = "0.3"
		purchase_record["invoice"]["lines"][0]["withholding"].clear()
		self.assertEqual(self.book.open("new")["lines"][0]["withholding"], split)

	def test_missing_buyer_blocks_purchase(self):
		self.rule["withholding"] = {"kind": "vat", "rate": "0.5"}
		self.options["buyer_tax_id"] = "  "
		line = quote(**self.options)["lines"][0]
		self.assertEqual(line["tax_status"], "not_calculated")
		self.assertEqual(line["reason_code"], "TAX_MISSING_TAX_ID")
		self.assertIsNone(line["tax"])
		self.assertNotIn("withholding", line)
		with self.assertRaises(PurchaseBlockedError):
			self.issue("blocked")
		self.assertEqual(len(self.book), 0)

	def test_old_invoice_keeps_original_fields(self):
		old = deepcopy(self.issue("old")["invoice"])
		self.rule["withholding"] = {"kind": "income", "rate": "0.1"}
		self.options["discount"] = "10.00"
		split = quote(**self.options)["lines"][0]["withholding"]
		self.assertEqual(split["buyer_tax"]["value"], "9.00")
		self.assertEqual(split["seller_tax"]["value"], "18.00")
		self.assertEqual(split["payable"]["value"], "99.00")
		self.assertNotIn("withholding", old["lines"][0])
		self.assertEqual(self.book.open("old"), old)

	def test_half_cent_stays_with_seller_on_each_line(self):
		self.rule["withholding"] = {"kind": "vat", "rate": "0.5"}
		self.options["lines"] = [{"line_id": key, "net": "0.05", "tax_class": "sample"} for key in "AB"]
		for line in quote(**self.options)["lines"]:
			self.assertEqual(line["withholding"]["buyer_tax"]["value"], "0.00")
			self.assertEqual(line["withholding"]["seller_tax"]["value"], "0.01")

	def test_invalid_rules_fail_closed(self):
		for rate in ("0", "1.1", "-1", "NaN", 0.5, None):
			self.rule["withholding"] = {"kind": "vat", "rate": rate}
			with self.subTest(rate=rate), self.assertRaises(ValueError):
				quote(**self.options)
