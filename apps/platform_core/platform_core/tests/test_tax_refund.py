"""Line refund recorded once per idempotency key (AJA-1758, AJA-1731).

The expected amounts come from the task, not from the code. The refund result must follow the
TaxResult schema in contracts/tax_result.openapi.json (AJA-1756). The key rules come from
contracts/idempotency.md (AJA-1749). All rates and country codes here are fictional.

Standard library only. Run from the repository root:

python3 -I -m unittest discover -s apps/platform_core/platform_core/tests -t apps/platform_core -p test_tax_refund.py -v
"""

from __future__ import annotations

import copy
import threading
import unittest
import uuid

from platform_core.tax_quote import quote
from platform_core.tax_refund import (
	IdempotencyKeyMissingError,
	IdempotencyKeyReusedError,
	InMemoryRefundStore,
	RefundLedger,
	refund,
)
from platform_core.tests.test_tax_quote import LINE_A, LINE_B, RULES, SCHEMA, validate


def fictional_key(number: int) -> str:
	"""Build a fixed, valid UUID 4 for tests. It is test data, not a secret."""
	return str(uuid.UUID(int=number, version=4))


# The numbers hold hex letters, so the upper-case form of a key differs from the key.
PURCHASE_KEY = fictional_key(0xA1)
REFUND_KEY = fictional_key(0xB2)
OTHER_KEY = fictional_key(0xC3)


def purchase_invoice():
	"""The 153.00 gross invoice from the task: A 100.00 at 10, B 50.00 at 20, discount 15.00."""
	priced = quote([LINE_A, LINE_B], billing_country="ZZ", currency="EUR", discount="15.00", rules=RULES)
	purchase = {
		**priced,
		"operation": "purchase",
		"idempotency_key": PURCHASE_KEY,
		"invoice": {
			"invoice_number": "INV-0001",
			"issued_on": "2026-01-15",
			"currency": "EUR",
			"lines": copy.deepcopy(priced["lines"]),
			"totals": copy.deepcopy(priced["totals"]),
		},
	}
	validate(purchase, SCHEMA)
	return purchase


class MeetingLedger(RefundLedger):
	"""A ledger that makes two requests meet between the key check and the write.

	`refund` reads the refunded lines after the key check and before it writes. Each request
	waits here for the other one. Without a lock both requests pass the checks and both write.
	With a lock the second request never arrives, so the first one stops waiting and goes on.
	"""

	def __init__(self) -> None:
		super().__init__(InMemoryRefundStore())
		self.meeting = threading.Barrier(2, timeout=0.5)

	def refunded_line_ids(self, invoice_number: str) -> set[str]:
		# Read first, then wait. Both requests then hold a reading taken before any write.
		found = super().refunded_line_ids(invoice_number)
		try:
			self.meeting.wait()
		except threading.BrokenBarrierError:
			pass
		return found


class TaxRefundTest(unittest.TestCase):
	def setUp(self):
		self.invoice = purchase_invoice()
		self.ledger = RefundLedger(InMemoryRefundStore())

	def refund_b(self, key=REFUND_KEY, line_ids=("B",), number="CRN-0001", issued_on="2026-02-01"):
		refund_result = refund(
			self.invoice,
			line_ids,
			idempotency_key=key,
			ledger=self.ledger,
			refund_number=number,
			issued_on=issued_on,
		)
		validate(refund_result, SCHEMA)
		return refund_result

	# Test 1: only line B is refunded. Refund 54.00, remaining gross 99.00.
	def test_only_line_b_is_refunded(self):
		self.assertEqual(self.invoice["totals"]["gross"]["value"], "153.00")
		refund_result = self.refund_b()

		self.assertEqual(refund_result["operation"], "refund")
		self.assertEqual(refund_result["idempotency_key"], REFUND_KEY)
		self.assertEqual([line["line_id"] for line in refund_result["lines"]], ["B"])
		self.assertEqual(refund_result["totals"]["net"]["value"], "45.00")
		self.assertEqual(refund_result["totals"]["tax"]["value"], "9.00")
		self.assertEqual(refund_result["totals"]["gross"]["value"], "54.00")
		self.assertEqual(refund_result["invoice"]["invoice_number"], "CRN-0001")
		self.assertEqual(refund_result["invoice"]["totals"]["gross"]["value"], "54.00")

		self.assertEqual(self.ledger.refunded_gross("INV-0001"), "54.00")
		self.assertEqual(self.ledger.remaining_gross(self.invoice), "99.00")
		self.assertEqual(len(self.ledger.entries), 1)
		entry = self.ledger.entries[0]
		self.assertEqual(entry["entry_type"], "refund")
		self.assertEqual(entry["invoice_number"], "INV-0001")
		self.assertEqual(entry["refund_number"], "CRN-0001")
		self.assertEqual(entry["gross"], {"value": "54.00", "currency": "EUR"})

	# Test 2: the reply is lost and the same refund comes again with the same key.
	def test_same_refund_again_keeps_the_total(self):
		first = self.refund_b()
		# The client retries later. Number and date of the retry must not open a new record.
		again = self.refund_b(number="CRN-0002", issued_on="2026-02-02")

		self.assertEqual(again, first)
		self.assertEqual(again["invoice"]["invoice_number"], "CRN-0001")
		self.assertEqual(self.ledger.refunded_gross("INV-0001"), "54.00")
		self.assertEqual(self.ledger.remaining_gross(self.invoice), "99.00")
		# Acceptance 2: the repeated refund opens no second accounting entry.
		self.assertEqual(len(self.ledger.entries), 1)
		self.assertEqual(len(self.ledger.refunds), 1)

	def test_stored_refund_is_not_changed_by_the_caller(self):
		first = self.refund_b()
		first["totals"]["gross"]["value"] = "0.00"
		self.assertEqual(self.refund_b()["totals"]["gross"]["value"], "54.00")
		self.assertEqual(self.ledger.refunded_gross("INV-0001"), "54.00")

	def refund_b_twice_at_once(self, keys):
		"""Run two refunds of line B at the same time. Return what each call got."""
		self.ledger = MeetingLedger()
		outcomes = [None, None]

		def call(index):
			try:
				outcomes[index] = self.refund_b(key=keys[index], number=f"CRN-000{index + 1}")
			except ValueError as error:
				outcomes[index] = error

		threads = [threading.Thread(target=call, args=(index,)) for index in range(2)]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(timeout=10)
		self.assertFalse(any(thread.is_alive() for thread in threads))
		return outcomes

	def test_same_key_twice_at_once_writes_one_entry(self):
		"""Two requests with the same key arrive together. Only one may write."""
		first, second = self.refund_b_twice_at_once((REFUND_KEY, REFUND_KEY))

		# Acceptance 2: the repeated refund opens no second accounting entry.
		self.assertEqual(len(self.ledger.entries), 1)
		self.assertEqual(len(self.ledger.refunds), 1)
		self.assertEqual(self.ledger.refunded_gross("INV-0001"), "54.00")
		self.assertEqual(self.ledger.remaining_gross(self.invoice), "99.00")
		# Both calls get the first result.
		self.assertIsInstance(first, dict)
		self.assertEqual(second, first)
		self.assertEqual(first["invoice"]["invoice_number"], self.ledger.entries[0]["refund_number"])

	def test_same_line_twice_at_once_with_two_keys_is_refunded_once(self):
		"""Two requests with different keys refund line B together. Only one may win."""
		outcomes = self.refund_b_twice_at_once((REFUND_KEY, OTHER_KEY))

		self.assertEqual(len(self.ledger.entries), 1)
		self.assertEqual(self.ledger.refunded_gross("INV-0001"), "54.00")
		self.assertEqual(self.ledger.remaining_gross(self.invoice), "99.00")
		self.assertEqual(sum(isinstance(outcome, dict) for outcome in outcomes), 1)
		self.assertEqual(sum(isinstance(outcome, ValueError) for outcome in outcomes), 1)

	def test_same_key_with_other_content_is_refused(self):
		self.refund_b()
		with self.assertRaises(IdempotencyKeyReusedError):
			self.refund_b(line_ids=("A",))
		self.assertEqual(len(self.ledger.entries), 1)
		self.assertEqual(self.ledger.refunded_gross("INV-0001"), "54.00")

	def test_line_is_not_refunded_twice_with_a_new_key(self):
		self.refund_b()
		with self.assertRaises(ValueError):
			self.refund_b(key=OTHER_KEY, number="CRN-0002")
		self.assertEqual(len(self.ledger.entries), 1)
		self.assertEqual(self.ledger.remaining_gross(self.invoice), "99.00")

	def test_other_line_with_a_new_key_is_a_second_refund(self):
		self.refund_b()
		second = self.refund_b(key=OTHER_KEY, line_ids=("A",), number="CRN-0002")
		self.assertEqual(second["totals"]["gross"]["value"], "99.00")
		self.assertEqual(self.ledger.refunded_gross("INV-0001"), "153.00")
		self.assertEqual(self.ledger.remaining_gross(self.invoice), "0.00")
		self.assertEqual(len(self.ledger.entries), 2)

	def test_key_must_be_a_lowercase_uuid4(self):
		for bad in (None, "", "abc", REFUND_KEY.upper(), "9c1d2e3f-4a5b-1c6d-8e7f-0a1b2c3d4e5f"):
			with self.subTest(key=bad):
				with self.assertRaises(IdempotencyKeyMissingError):
					self.refund_b(key=bad)
		self.assertEqual(self.ledger.entries, [])

	def test_bad_requests_write_nothing(self):
		cases = {
			"unknown line": {"line_ids": ("X",)},
			"no line": {"line_ids": ()},
			"line twice": {"line_ids": ("B", "B")},
			"no refund number": {"number": " "},
			"bad date": {"issued_on": "01.02.2026"},
		}
		for name, change in cases.items():
			with self.subTest(case=name):
				with self.assertRaises(ValueError):
					self.refund_b(**change)
		self.assertEqual(self.ledger.entries, [])
		self.assertEqual(self.ledger.refunds, {})

	def test_line_ids_must_be_a_list_of_strings(self):
		"""A single string is not a line list. "AB" must not refund lines A and B."""
		for bad in ("AB", "B", b"B", ["B", 2]):
			with self.subTest(line_ids=bad):
				with self.assertRaises(ValueError):
					self.refund_b(line_ids=bad)
		self.assertEqual(self.ledger.entries, [])
		self.assertEqual(self.ledger.refunds, {})

	def test_invoice_with_a_repeated_line_id_is_refused(self):
		"""Two lines share the id A. One id must not refund both lines."""
		self.invoice["invoice"]["lines"][1]["line_id"] = "A"
		with self.assertRaises(ValueError):
			self.refund_b(line_ids=("A",))
		self.assertEqual(self.ledger.entries, [])
		self.assertEqual(self.ledger.refunds, {})

	def test_quote_without_invoice_is_not_refunded(self):
		priced = quote([LINE_A, LINE_B], billing_country="ZZ", currency="EUR", discount="15.00", rules=RULES)
		with self.assertRaises(ValueError):
			refund(
				priced,
				("B",),
				idempotency_key=REFUND_KEY,
				ledger=self.ledger,
				refund_number="CRN-0001",
				issued_on="2026-02-01",
			)
		self.assertEqual(self.ledger.entries, [])

	def test_refund_reads_the_frozen_invoice_copy(self):
		"""A later rate change edits the live lines. The refund still uses the invoice copy."""
		self.invoice["lines"][1]["tax_rate"] = "99"
		self.invoice["lines"][1]["tax"]["value"] = "44.55"
		refund_result = self.refund_b()
		self.assertEqual(refund_result["lines"][0]["tax_rate"], "20")
		self.assertEqual(refund_result["totals"]["gross"]["value"], "54.00")


if __name__ == "__main__":
	unittest.main()
