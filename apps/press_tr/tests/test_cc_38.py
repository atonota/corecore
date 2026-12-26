# SPDX-License-Identifier: AGPL-3.0
"""CC-38: a payment may be tried again after a failed card payment.

The expected behaviour comes from the CC-38 criteria and ``contracts/idempotency.md`` section 8,
step 14: a "SUCCESS" payment adds the credit and settles the waiting invoice.

- CC-38-A: a failed answer, then a valid payment. The subscription grows by one period and the
  debt is closed.
- CC-38-B: only a failed answer, on another account. No new period opens and the paid period is
  not cut short.

Both cases go through ``press_tr.api.billing.iyzico_webhook``, the endpoint iyzico calls. The
tests use a fake iyzico server and fake keys. No real card is charged.

Press is not installed here. ``FakePressBilling`` stands in for the Press job that press_tr
queues after the charge. It follows Press 7a4384d:

- ``press/press/doctype/team/team.py`` ``enqueue_finalize_unpaid_for_team`` calls
  ``finalize_invoice`` on every "Unpaid" "Subscription" invoice of the team.
- ``press/press/doctype/invoice/invoice.py`` ``finalize_invoice`` applies the credit balance
  (``apply_credit_balance``). An invoice with nothing left to pay becomes "Paid", and
  ``ensure_next_invoice_exists`` opens the invoice of the next period.
"""

import json
import unittest
from datetime import date, timedelta
from decimal import Decimal

from iyzico_stubs import FakeFrappe, FakeIyzico, load
from test_iyzico_webhook import BASE_URL, CONF, notification, sign

PAYMENT = "PTR Iyzico Payment Record"
PRESS_FINALIZE_UNPAID_JOB = "press.press.doctype.team.team.enqueue_finalize_unpaid_for_team"
# Idempotency-Key values of the two checkout requests. A new attempt sends a new key.
FIRST_REQUEST_ID = "8c1f2d3e-4b5a-4c6d-8e7f-0a1b2c3d4e5f"
RETRY_REQUEST_ID = "1a2b3c4d-5e6f-4a7b-9c8d-7e6f5a4b3c2d"


def month_end(day):
	next_month = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
	return next_month - timedelta(days=1)


class FakePressBilling:
	"""The Press invoice job that press_tr queues. It reads and writes the fake records."""

	def __init__(self, fake):
		self.fake = fake

	def run(self):
		"""Run the queued jobs once, like a worker, and empty the queue."""
		jobs, self.fake.jobs = self.fake.jobs, []
		for method, kwargs in jobs:
			if method != PRESS_FINALIZE_UNPAID_JOB:
				raise AssertionError(f"press_tr queued an unknown job: {method}")
			self.finalize_unpaid_for_team(**kwargs)

	def credit_left(self, team):
		ledger = self.fake.records.get("Balance Transaction", {}).values()
		added = sum((row["amount"] for row in ledger if row["team"] == team), Decimal(0))
		used = sum(
			(row["applied_credits"] for row in self.invoices().values() if row["team"] == team),
			Decimal(0),
		)
		return added - used

	def invoices(self):
		return self.fake.records.setdefault("Invoice", {})

	def finalize_unpaid_for_team(self, team):
		unpaid = [
			name
			for name, row in sorted(self.invoices().items())
			if row["team"] == team and row["status"] == "Unpaid" and row["type"] == "Subscription"
		]
		for name in unpaid:
			invoice = self.invoices()[name]
			applied = min(invoice["amount_due"], max(self.credit_left(team), Decimal(0)))
			invoice["applied_credits"] += applied
			invoice["amount_due"] -= applied
			if invoice["amount_due"] == 0:
				invoice["status"] = "Paid"
				self.open_next_period(invoice)
		self.fake.commit()

	def open_next_period(self, invoice):
		start = invoice["period_end"] + timedelta(days=1)
		if any(
			row["team"] == invoice["team"] and row["period_start"] == start
			for row in self.invoices().values()
		):
			return
		add_invoice(self.fake, invoice["team"], start, month_end(start), "Draft", Decimal(0))


def add_invoice(fake, team, start, end, status, amount_due):
	rows = fake.records.setdefault("Invoice", {})
	name = f"inv-{team}-{start.isoformat()}"
	rows[name] = {
		"team": team,
		"type": "Subscription",
		"status": status,
		"period_start": start,
		"period_end": end,
		"amount_due": amount_due,
		"applied_credits": Decimal(0),
	}
	return name


class RetryAfterFailedPayment(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF)
		self.fake.records["Team"]["team-b"] = {
			"user": "second-owner@example.test",
			"country": "Türkiye",
			"billing_address": "address-b",
		}
		self.fake.records["Address"]["address-b"] = {"country": "Türkiye"}
		self.fake.commit()
		self.server = FakeIyzico(BASE_URL)
		# Load iyzico first. The endpoint module then calls this same fresh module.
		self.iyzico, self.billing = load(
			self, self.fake, self.server, "press_tr.iyzico", "press_tr.api.billing"
		)
		self.press = FakePressBilling(self.fake)

	def submit_payment(self, team, key, payment_status, reference):
		"""Open the iyzico form, let iyzico answer, then post its signed notification."""
		form = self.iyzico.start_checkout(team, key, Decimal("100.00"), terms_accepted=True)
		self.server.payment_status = payment_status
		body = notification(form["token"], form["conversation_id"], reference=reference, status=payment_status)
		self.fake.request.body = json.dumps(body).encode()
		self.fake.request.headers = {"X-IYZ-SIGNATURE-V3": sign(body)}
		self.assertEqual(self.billing.iyzico_webhook(), {"processed": True, "replayed": False})
		return form["conversation_id"]

	def invoices(self, team):
		rows = self.fake.records.get("Invoice", {})
		return {name: dict(row) for name, row in rows.items() if row["team"] == team}

	def charges(self, team):
		rows = self.fake.records.get("Balance Transaction", {}).values()
		return [row for row in rows if row["team"] == team]

	def test_cc_38_a_valid_payment_after_a_failed_answer_extends_the_subscription(self):
		debt = add_invoice(
			self.fake, "team-a", date(2026, 11, 1), date(2026, 11, 30), "Unpaid", Decimal("100.00")
		)
		self.fake.commit()

		failed = self.submit_payment("team-a", FIRST_REQUEST_ID, "FAILURE", "ref-fail")
		self.press.run()

		# The failed try is its own record. It charges nothing and leaves the debt open.
		self.assertEqual(self.fake.records[PAYMENT][failed]["status"], "Failed")
		self.assertEqual(self.charges("team-a"), [])
		self.assertEqual(self.invoices("team-a")[debt]["status"], "Unpaid")

		paid = self.submit_payment("team-a", RETRY_REQUEST_ID, "SUCCESS", "ref-retry")
		self.press.run()

		self.assertNotEqual(paid, failed)
		self.assertEqual(self.fake.records[PAYMENT][failed]["status"], "Failed")
		self.assertEqual(self.fake.records[PAYMENT][paid]["status"], "SUCCESS")
		self.assertEqual([row["amount"] for row in self.charges("team-a")], [Decimal("100.00")])
		invoices = self.invoices("team-a")
		# The debt is closed with the retried payment.
		self.assertEqual(invoices[debt]["status"], "Paid")
		self.assertEqual(invoices[debt]["amount_due"], Decimal("0.00"))
		self.assertEqual(invoices[debt]["applied_credits"], Decimal("100.00"))
		# The subscription grows by exactly one period.
		next_periods = [row for name, row in invoices.items() if name != debt]
		self.assertEqual(len(next_periods), 1)
		self.assertEqual(next_periods[0]["period_start"], date(2026, 12, 1))
		self.assertEqual(next_periods[0]["period_end"], date(2026, 12, 31))
		self.assertEqual([row["status"] for row in invoices.values()].count("Unpaid"), 0)

	def test_cc_38_b_only_a_failed_answer_opens_no_period_and_keeps_the_paid_one(self):
		paid_period = add_invoice(
			self.fake, "team-b", date(2026, 10, 1), date(2026, 10, 31), "Paid", Decimal(0)
		)
		current = add_invoice(
			self.fake, "team-b", date(2026, 11, 1), date(2026, 11, 30), "Draft", Decimal(0)
		)
		self.fake.commit()
		before = self.invoices("team-b")

		failed = self.submit_payment("team-b", FIRST_REQUEST_ID, "FAILURE", "ref-only-fail")
		# No job touches the subscription, so no period opens and none is cut short.
		self.assertEqual(self.fake.jobs, [])
		self.press.run()

		self.assertEqual(self.fake.records[PAYMENT][failed]["status"], "Failed")
		self.assertIsNone(self.fake.records[PAYMENT][failed].get("amount_paid"))
		self.assertEqual(self.charges("team-b"), [])
		self.assertEqual(self.fake.mails, [])
		self.assertEqual(self.invoices("team-b"), before)
		self.assertEqual(self.invoices("team-b")[paid_period]["period_end"], date(2026, 10, 31))
		self.assertEqual(self.invoices("team-b")[current]["period_end"], date(2026, 11, 30))
		# The other account is untouched.
		self.assertEqual(self.invoices("team-a"), {})


if __name__ == "__main__":
	unittest.main()
