# SPDX-License-Identifier: MIT
"""Acceptance run of the tax work (AJA-1762, parent AJA-1731).

One test per acceptance area of AJA-1731. The tests chain the real modules: quote, purchase,
invoice export and refund. The expected amounts come from the worked example of the task and
from contracts/tax-result.md, not from the code. All rates and country codes are fictional.

The screen shows the quote result. The document is the frozen invoice and its export file.
The accounting record is the refund ledger entry. All three must show the same amounts.

Standard library only. Run from the repository root:

python3 -I -m unittest discover -s apps/platform_core/platform_core/tests -t apps/platform_core -p test_tax_acceptance.py -v
"""

from __future__ import annotations

import csv
import datetime
import io
import unittest
import uuid
from decimal import Decimal

from platform_core.invoice_export import to_csv
from platform_core.tax_invoice import (
	InMemoryInvoiceStore,
	InvoiceBook,
	PurchaseBlockedError,
	purchase,
)
from platform_core.tax_quote import quote
from platform_core.tax_refund import InMemoryRefundStore, RefundLedger, refund
from platform_core.tests.test_tax_quote import LINE_A, LINE_B, RULES, SCHEMA, validate

ISSUED_ON = datetime.date(2026, 1, 15)


def fictional_key(number: int) -> str:
	"""A fixed, valid UUID 4 for tests. It is test data, not a secret."""
	return str(uuid.UUID(int=number, version=4))


PURCHASE_KEY = fictional_key(0xA1)
REFUND_KEY = fictional_key(0xB2)


def screen(**extra):
	"""What the price card shows: a quote of the worked example (A 100.00, B 50.00, discount 15.00)."""
	args = {"billing_country": "ZZ", "currency": "EUR", "discount": "15.00", "rules": RULES}
	args.update(extra)
	return quote([LINE_A, LINE_B], **args)


def buy(book, **extra):
	args = {
		"billing_country": "ZZ",
		"currency": "EUR",
		"discount": "15.00",
		"rules": RULES,
		"idempotency_key": PURCHASE_KEY,
		"invoice_number": "INV-1762",
		"issued_on": ISSUED_ON,
		"book": book,
	}
	args.update(extra)
	return purchase([LINE_A, LINE_B], **args)


def totals(tax_result):
	return {name: tax_result["totals"][name]["value"] for name in ("net", "tax", "gross")}


def csv_totals(invoice):
	rows = list(csv.DictReader(io.StringIO(to_csv(invoice))))
	total = [row for row in rows if row["row_type"] == "total"]
	return {name: total[0][name] for name in ("net", "tax", "gross")}


class TaxAcceptanceTest(unittest.TestCase):
	# Test 1 (AJA-1756): every result follows the shared contract.
	def test_1_quote_purchase_and_refund_follow_the_contract(self):
		book = InvoiceBook(InMemoryInvoiceStore())
		ledger = RefundLedger(InMemoryRefundStore())
		bought = buy(book)
		returned = refund(
			bought,
			["B"],
			idempotency_key=REFUND_KEY,
			ledger=ledger,
			refund_number="REF-1762",
			issued_on="2026-01-16",
		)
		for tax_result in (screen(), bought, returned):
			validate(tax_result, SCHEMA)

	# Test 2 (AJA-1757): the user sees the right price and the right tax.
	def test_2_worked_example_gives_135_18_153(self):
		self.assertEqual(totals(screen()), {"net": "135.00", "tax": "18.00", "gross": "153.00"})

	# Test 3 (AJA-1761, server part): each line carries a short label key for a 320 px screen.
	def test_3_each_line_has_a_short_and_a_long_label_key(self):
		for line in screen()["lines"]:
			status = line["tax_status"]
			self.assertEqual(line["label_key_short"], f"tax.status.{status}.short")
			self.assertEqual(line["label_key_long"], f"tax.status.{status}.long")

	# Test 4 (AJA-1757): the language changes no amount; the billing country does.
	def test_4_language_keeps_the_amount_and_country_recalculates(self):
		base = totals(screen())
		for language in ("tr", "en", "de"):
			self.assertEqual(totals(screen(language=language)), base)
		# QZ has fictional rates 5 and 15: 90.00 * 5% + 45.00 * 15% = 4.50 + 6.75.
		self.assertEqual(
			totals(screen(billing_country="QZ")), {"net": "135.00", "tax": "11.25", "gross": "146.25"}
		)

	# Test 5 (AJA-1758): a refund is recorded once per idempotency key.
	def test_5_refund_repeated_with_the_same_key_is_recorded_once(self):
		bought = buy(InvoiceBook(InMemoryInvoiceStore()))
		ledger = RefundLedger(InMemoryRefundStore())
		first = refund(
			bought,
			["B"],
			idempotency_key=REFUND_KEY,
			ledger=ledger,
			refund_number="REF-1762",
			issued_on="2026-01-16",
		)
		# The answer is lost on the way. The client sends the same request again.
		again = refund(
			bought,
			["B"],
			idempotency_key=REFUND_KEY,
			ledger=ledger,
			refund_number="REF-1762",
			issued_on="2026-01-16",
		)
		self.assertEqual(again, first)
		self.assertEqual(len(ledger.entries), 1)
		self.assertEqual(ledger.refunded_gross("INV-1762"), "54.00")

	# Test 6 (AJA-1759): service down, slow service and a lost purchase answer.
	def test_6_service_down_and_timeout_block_and_a_lost_answer_is_safe(self):
		book = InvoiceBook(InMemoryInvoiceStore())
		with self.assertRaises(PurchaseBlockedError) as down:
			buy(book, rules=None)
		self.assertEqual(down.exception.reason_codes, ["TAX_SERVICE_UNAVAILABLE"])

		slow = screen(rules=None, rules_timed_out=True)
		self.assertIsNone(slow["totals"]["tax"])
		self.assertEqual({line["reason_code"] for line in slow["lines"]}, {"TAX_SERVICE_TIMEOUT"})
		self.assertEqual({line["tax_status"] for line in slow["lines"]}, {"service_unavailable"})
		validate(slow, SCHEMA)
		with self.assertRaises(PurchaseBlockedError) as late:
			buy(book, rules=None, rules_timed_out=True)
		self.assertEqual(late.exception.tax_status, "service_unavailable")
		self.assertEqual(late.exception.reason_codes, ["TAX_SERVICE_TIMEOUT"])
		self.assertEqual(len(book), 0)
		with self.assertRaises(ValueError):
			screen(rules_timed_out=True)  # A timeout and a rule table cannot both be true.

		first = buy(book)
		again = buy(book)  # The purchase answer was lost. The client tries again.
		self.assertEqual(again["invoice"], first["invoice"])
		self.assertEqual(len(book), 1)

	# Test 7 (AJA-1760): the screen, the document and the accounting record show the same amount.
	def test_7_screen_document_and_ledger_show_the_same_amount(self):
		book = InvoiceBook(InMemoryInvoiceStore())
		ledger = RefundLedger(InMemoryRefundStore())
		shown = totals(screen())
		bought = buy(book)
		document = book.open("INV-1762")
		self.assertEqual(totals(document), shown)
		self.assertEqual(csv_totals(document), shown)

		refund(
			bought,
			["A", "B"],
			idempotency_key=REFUND_KEY,
			ledger=ledger,
			refund_number="REF-1762",
			issued_on="2026-01-16",
		)
		entry = ledger.entries[0]
		self.assertEqual({name: entry[name]["value"] for name in ("net", "tax", "gross")}, shown)
		self.assertEqual(ledger.remaining_gross(bought), "0.00")
		self.assertEqual(Decimal(shown["net"]) + Decimal(shown["tax"]), Decimal(shown["gross"]))


if __name__ == "__main__":
	unittest.main()
