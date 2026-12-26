"""Tax service down and old invoices (AJA-1759, AJA-1731).

Test 1: the tax service is down. The result says so, the tax is never "0.00" and the purchase
does not finish.
Test 2: the rate changes after an invoice is issued. Opening the old invoice gives back the
original date, rate and amount.

The expected amounts come from the task, not from the code. All rates and country codes are
fictional. Standard library only. Run from the repository root:

python3.14 -I -m unittest discover -s apps/platform_core/platform_core/tests -t apps/platform_core -p 'test_tax_*.py' -v
"""

from __future__ import annotations

import copy
import datetime
import threading
import unittest

from platform_core.tax_invoice import (
	InMemoryInvoiceStore,
	InvoiceBook,
	PurchaseBlockedError,
	purchase,
)
from platform_core.tax_quote import quote
from platform_core.tests.test_tax_quote import COMPONENTS, LINE_A, LINE_B, RULES, SCHEMA, validate

OPERATION_ID = "3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b"
ISSUED = datetime.date(2026, 11, 27)


def memory_book() -> InvoiceBook:
	return InvoiceBook(InMemoryInvoiceStore())


def buy(book, rules, number="INV-TEST-0001", **extra):
	args = {
		"billing_country": "ZZ",
		"currency": "EUR",
		"discount": "15.00",
		"rules": rules,
		"idempotency_key": OPERATION_ID,
		"invoice_number": number,
		"issued_on": ISSUED,
		"book": book,
	}
	return purchase([LINE_A, LINE_B], **{**args, **extra})


class TaxServiceDownTest(unittest.TestCase):
	def test_quote_says_service_down_and_tax_is_not_zero(self):
		down_quote = quote(
			[LINE_A, LINE_B], billing_country="ZZ", currency="EUR", discount="15.00", rules=None
		)
		validate(down_quote, SCHEMA)
		for line in down_quote["lines"]:
			self.assertEqual(line["tax_status"], "service_unavailable")
			self.assertEqual(line["reason_code"], "TAX_SERVICE_UNAVAILABLE")
			self.assertEqual(line["label_key_short"], "tax.status.service_unavailable.short")
			self.assertIsNone(line["tax"])
			self.assertIsNone(line["gross"])
		self.assertIsNone(down_quote["totals"]["tax"])
		self.assertIsNone(down_quote["totals"]["gross"])
		self.assertNotIn('"0.00"', repr([line["tax"] for line in down_quote["lines"]]))

	def test_purchase_does_not_finish_when_service_down(self):
		book = memory_book()
		with self.assertRaises(PurchaseBlockedError) as caught:
			buy(book, rules=None)
		self.assertEqual(caught.exception.tax_status, "service_unavailable")
		self.assertEqual(caught.exception.reason_codes, ["TAX_SERVICE_UNAVAILABLE"])
		self.assertEqual(caught.exception.label_key_short, "tax.status.service_unavailable.short")
		self.assertEqual(len(book), 0)
		with self.assertRaises(KeyError):
			book.open("INV-TEST-0001")

	def test_purchase_does_not_finish_when_tax_not_calculated(self):
		book = memory_book()
		with self.assertRaises(PurchaseBlockedError) as caught:
			purchase(
				[LINE_A],
				billing_country="XX",
				currency="EUR",
				discount="0",
				rules=RULES,
				idempotency_key=OPERATION_ID,
				invoice_number="INV-TEST-0001",
				issued_on=ISSUED,
				book=book,
			)
		self.assertEqual(caught.exception.tax_status, "not_calculated")
		self.assertEqual(caught.exception.reason_codes, ["TAX_UNSUPPORTED_COUNTRY"])
		self.assertEqual(len(book), 0)

	def test_purchase_needs_an_idempotency_key(self):
		with self.assertRaises(ValueError):
			buy(memory_book(), rules=RULES, idempotency_key=None)

	def test_idempotency_key_with_trailing_newline_is_refused(self):
		book = memory_book()
		with self.assertRaises(ValueError):
			buy(book, rules=RULES, idempotency_key=OPERATION_ID + "\n")
		self.assertEqual(len(book), 0)

	def test_invoice_number_must_be_text(self):
		book = memory_book()
		for bad_number in (123, "", None):
			with self.subTest(invoice_number=bad_number), self.assertRaises(ValueError):
				buy(book, rules=RULES, number=bad_number)
		self.assertEqual(len(book), 0)

	def test_purchase_works_when_service_is_up(self):
		book = memory_book()
		receipt = buy(book, rules=RULES)
		validate(receipt, SCHEMA)
		self.assertEqual(receipt["operation"], "purchase")
		self.assertEqual(receipt["idempotency_key"], OPERATION_ID)
		self.assertEqual(receipt["totals"]["gross"]["value"], "153.00")
		self.assertEqual(receipt["invoice"]["invoice_number"], "INV-TEST-0001")
		self.assertEqual(receipt["invoice"]["issued_on"], "2026-11-27")
		self.assertEqual(len(book), 1)


class OldInvoiceTest(unittest.TestCase):
	def test_rate_change_keeps_old_invoice(self):
		book = memory_book()
		buy(book, rules=RULES)

		# The fictional rates change after the invoice was issued.
		new_rules = copy.deepcopy(RULES)
		new_rules["ZZ"]["reduced"]["rate"] = "25"
		new_rules["ZZ"]["standard"]["rate"] = "30"
		today = quote(
			[LINE_A, LINE_B], billing_country="ZZ", currency="EUR", discount="15.00", rules=new_rules
		)
		self.assertEqual([line["tax_rate"] for line in today["lines"]], ["25", "30"])

		old = book.open("INV-TEST-0001")
		validate(old, COMPONENTS["invoiceSnapshot"])
		self.assertEqual(old["issued_on"], "2026-11-27")
		self.assertEqual([line["tax_rate"] for line in old["lines"]], ["10", "20"])
		self.assertEqual([line["tax"]["value"] for line in old["lines"]], ["9.00", "9.00"])
		self.assertEqual(old["totals"]["net"]["value"], "135.00")
		self.assertEqual(old["totals"]["tax"]["value"], "18.00")
		self.assertEqual(old["totals"]["gross"]["value"], "153.00")

	def test_changing_rule_table_after_issue_does_not_reach_invoice(self):
		book = memory_book()
		rules = copy.deepcopy(RULES)
		buy(book, rules=rules)
		rules["ZZ"]["reduced"]["rate"] = "99"
		self.assertEqual(book.open("INV-TEST-0001")["lines"][0]["tax_rate"], "10")

	def test_opening_is_a_read_and_cannot_edit_the_invoice(self):
		book = memory_book()
		buy(book, rules=RULES)
		first = book.open("INV-TEST-0001")
		first["totals"]["gross"]["value"] = "1.00"
		first["lines"][0]["tax_rate"] = "99"
		again = book.open("INV-TEST-0001")
		self.assertEqual(again["totals"]["gross"]["value"], "153.00")
		self.assertEqual(again["lines"][0]["tax_rate"], "10")

	def test_invoice_number_cannot_be_reissued_with_new_amounts(self):
		book = memory_book()
		buy(book, rules=RULES)
		new_rules = copy.deepcopy(RULES)
		new_rules["ZZ"]["reduced"]["rate"] = "25"
		with self.assertRaises(ValueError):
			buy(book, rules=new_rules)
		self.assertEqual(book.open("INV-TEST-0001")["lines"][0]["tax_rate"], "10")

	def test_two_calls_at_once_cannot_both_issue_one_number(self):
		# The first lookup waits inside the book, so a second call arrives before the first write.
		first_lookup_started = threading.Event()
		first_lookup_may_end = threading.Event()

		class SlowFirstLookup(dict):
			def get(self, *args):
				if not first_lookup_started.is_set():
					first_lookup_started.set()
					first_lookup_may_end.wait(5)
				return super().get(*args)

		book = InvoiceBook(InMemoryInvoiceStore(SlowFirstLookup()))
		refused = []

		def issue(gross):
			try:
				book.issue({"invoice_number": "INV-TEST-0001", "gross": gross})
			except ValueError:
				refused.append(gross)

		first = threading.Thread(target=issue, args=("153.00",))
		second = threading.Thread(target=issue, args=("999.00",))
		first.start()
		self.assertTrue(first_lookup_started.wait(5))
		second.start()
		second.join(0.3)
		first_lookup_may_end.set()
		first.join(5)
		second.join(5)

		self.assertEqual(refused, ["999.00"])
		self.assertEqual(book.open("INV-TEST-0001")["gross"], "153.00")


if __name__ == "__main__":
	unittest.main()
