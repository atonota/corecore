# SPDX-License-Identifier: MIT
"""Invoice terms from a fictional site's settings."""

import sys
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tax_invoice import PurchaseBlockedError
from platform_core.tests.test_tax_invoice import ISSUED, RULES, SCHEMA, buy, memory_book, validate


class InvoiceTermsTest(unittest.TestCase):
	def setUp(self):
		self.book = memory_book()
		self.rules = {"ZZ": {"max_days": 60, "procurement_code_pattern": "[A-Z]{2}[0-9]{4}"}}
		site = SimpleNamespace(conf={"invoice_country_rules": self.rules})
		self.enterContext(patch.dict(sys.modules, frappe=site))

	def test_ninety_days_blocked_before_issue(self):
		with self.assertRaises(PurchaseBlockedError) as error:
			buy(self.book, RULES, billing_country=" zz ", due_on=ISSUED + timedelta(days=90))
		self.assertEqual(error.exception.reason_codes, ["INVOICE_TERM_EXCEEDED"])
		self.assertEqual(len(self.book), 0)

	def test_country_without_rule_keeps_purchase(self):
		self.rules["XX"] = self.rules.pop("ZZ")
		due = ISSUED + timedelta(days=90)
		purchase_response = buy(self.book, RULES, due_on=due)
		self.assertEqual(purchase_response["invoice"]["due_on"], due.isoformat())
		validate(purchase_response, SCHEMA)

	def test_public_code_frozen_at_limit(self):
		purchase_response = buy(
			self.book,
			RULES,
			due_on=ISSUED + timedelta(days=60),
			public_buyer=True,
			procurement_code="AB1234",
		)
		validate(purchase_response, SCHEMA)
		invoice = purchase_response["invoice"]
		invoice["procurement_code"] = "CD5678"
		self.rules.clear()
		saved = self.book.open(invoice["invoice_number"])
		self.assertTrue(saved["public_buyer"])
		self.assertEqual(saved["procurement_code"], "AB1234")

	def test_country_pattern_rejects_partial_match(self):
		with self.assertRaises(PurchaseBlockedError) as error:
			buy(self.book, RULES, public_buyer=True, procurement_code="AB1234x")
		self.assertEqual(error.exception.reason_codes, ["INVALID_PROCUREMENT_CODE"])
		self.assertEqual(len(self.book), 0)

	def test_zero_day_rule_allows_only_same_day(self):
		self.rules["ZZ"]["max_days"] = 0
		for days, reason in ((-1, "INVALID_DUE_DATE"), (1, "INVOICE_TERM_EXCEEDED")):
			with self.subTest(days=days), self.assertRaises(PurchaseBlockedError) as error:
				buy(self.book, RULES, due_on=ISSUED + timedelta(days=days))
			self.assertEqual(error.exception.reason_codes, [reason])
		self.assertEqual(len(self.book), 0)
		self.assertEqual(buy(self.book, RULES, due_on=ISSUED)["invoice"]["due_on"], ISSUED.isoformat())

	def test_legacy_invoice_omits_optional_fields(self):
		invoice = buy(self.book, RULES)["invoice"]
		self.assertTrue({"due_on", "public_buyer", "procurement_code"}.isdisjoint(invoice))
