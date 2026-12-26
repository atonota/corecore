# SPDX-License-Identifier: AGPL-3.0
"""CC-P205: an operator reconciles iyzico payments whose notification never came.

The tests call the product HTTP method ``press_tr.api.billing.reconcile_payments``. They use the
in-memory ``frappe`` and the fake iyzico server of ``iyzico_stubs``. They never reach iyzico.
The evidence is the payment status, the number of credit entries, the receipts and the
"Notification Log" rows.
"""

import copy
import json
import sys
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from iyzico_stubs import NOW, FakeFrappe, FakeIyzico, load, load_file  # noqa: E402
from test_iyzico_webhook import BASE_URL, CONF, REQUEST_ID, notification, sign  # noqa: E402

ReconcilePaymentsAccessTests = load_file("press_tr/api/test_billing.py").ReconcilePaymentsAccessTests

PAYMENT = "PTR Iyzico Payment Record"
WEBHOOK = "PTR Iyzico Webhook Log"
OLD = NOW - timedelta(hours=2)


class ReconcileCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF)
		self.fake.roles = {"System Manager"}
		self.fake.records["Has Role"] = {
			"role-1": {"role": "System Manager", "parenttype": "User", "parent": "operator@example.test"},
			"role-2": {"role": "Press Admin", "parenttype": "User", "parent": "owner@example.test"},
		}
		self.fake.commit()
		self.server = FakeIyzico(BASE_URL)
		self.iyzico, self.billing = load(
			self, self.fake, self.server, "press_tr.iyzico", "press_tr.api.billing"
		)

	def checkout(self):
		return self.iyzico.start_checkout("team-a", REQUEST_ID, Decimal("100.00"), terms_accepted=True)

	def age(self, doctype, name):
		"""Make one record two hours old, older than the reconciliation limit."""
		self.fake.records[doctype][name]["creation"] = OLD
		self.fake.commit()

	def waiting_payment(self):
		form = self.checkout()
		self.age(PAYMENT, form["conversation_id"])
		return form["conversation_id"]

	def deliver(self, body):
		return self.iyzico.handle_notification(json.dumps(body).encode(), sign(body))

	def payments(self):
		return self.fake.records.get(PAYMENT, {})

	def charges(self):
		return list(self.fake.records.get("Balance Transaction", {}).values())

	def alerts(self):
		return list(self.fake.committed.get("Notification Log", {}).values())

	def second_payment(self):
		"""Two paid forms for one conversationId. The record holds only the second form."""
		self.server.lose_next_initialize = True
		with self.assertRaises(self.iyzico.IyzicoUnavailableError):
			self.checkout()
		form = self.checkout()
		name = form["conversation_id"]
		self.assertEqual(form["token"], "token-2")
		self.server.payment_ids = {"token-1": "pay-first-form", "token-2": "pay-second-form"}
		self.deliver(notification("token-2", name, reference="ref-2"))
		# iyzico also reports the lost first form as paid. It names no stored token.
		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.deliver(notification("token-1", name, reference="ref-1"))
		self.age(WEBHOOK, "ref-1")
		return name


class MissingNotification(ReconcileCase):
	def test_cc_p205_a_settles_a_paid_payment_without_notification(self):
		name = self.waiting_payment()

		report = self.billing.reconcile_payments()

		self.assertEqual(report, {"settled": [name], "failed": [], "pending": [], "review": []})
		self.assertEqual(self.payments()[name]["status"], "SUCCESS")
		self.assertEqual(self.payments()[name]["payment_id"], "pay-1")
		self.assertEqual(len(self.charges()), 1)
		self.assertEqual(self.charges()[0]["amount"], Decimal("100.00"))
		self.assertEqual(len(self.fake.mails), 1)

	def test_young_payment_is_not_asked(self):
		form = self.checkout()

		report = self.billing.reconcile_payments()

		self.assertEqual(report, {"settled": [], "failed": [], "pending": [], "review": []})
		self.assertEqual(self.payments()[form["conversation_id"]]["status"], "Pending")
		self.assertEqual(self.server.count(self.server.RETRIEVE), 0)

	def test_failed_and_unreachable_payments_are_reported_apart(self):
		name = self.waiting_payment()
		self.server.payment_status = "FAILURE"
		self.assertEqual(self.billing.reconcile_payments()["failed"], [name])
		self.assertEqual(self.payments()[name]["status"], "Failed")

		self.payments()[name]["status"] = "Pending"
		self.fake.commit()
		self.server.retrieve_down = True
		self.assertEqual(self.billing.reconcile_payments()["pending"], [name])
		self.assertEqual(self.charges(), [])

	def test_age_must_be_whole_minutes(self):
		self.waiting_payment()
		for minutes in ("0", "-5", "soon"):
			with self.subTest(minutes=minutes), self.assertRaises(Exception):
				self.billing.reconcile_payments(older_than_minutes=minutes)
		self.assertEqual(self.server.count(self.server.RETRIEVE), 0)


class SecondPayment(ReconcileCase):
	def test_cc_p205_b_second_successful_payment_goes_to_review(self):
		name = self.second_payment()
		self.assertEqual(len(self.charges()), 1)

		report = self.billing.reconcile_payments()

		self.assertEqual(len(report["review"]), 1)
		second = self.payments()[report["review"][0]]
		self.assertEqual(second["status"], "Review")
		self.assertEqual(second["duplicate_of"], name)
		self.assertEqual(second["token"], "token-1")
		self.assertEqual(second["payment_id"], "pay-first-form")
		self.assertEqual(second["team"], "team-a")
		self.assertEqual(self.payments()[name]["status"], "SUCCESS")
		self.assertEqual(self.payments()[name]["payment_id"], "pay-second-form")
		# The second payment gives nothing. The operator refunds it.
		self.assertEqual(len(self.charges()), 1)
		self.assertEqual(len(self.fake.mails), 1)
		self.assertEqual(self.fake.records[WEBHOOK]["ref-1"]["processed"], 1)
		self.assertEqual(
			[(alert["for_user"], alert["document_name"]) for alert in self.alerts()],
			[("operator@example.test", report["review"][0])],
		)


class RunTwice(ReconcileCase):
	def test_cc_p205_c_second_run_changes_nothing(self):
		self.second_payment()
		waiting = self.waiting_payment_of_another_key()
		first = self.billing.reconcile_payments()
		self.assertEqual(first["settled"], [waiting])
		self.assertEqual(len(first["review"]), 1)
		before = copy.deepcopy(self.fake.committed)

		second = self.billing.reconcile_payments()

		self.assertEqual(second, {"settled": [], "failed": [], "pending": [], "review": []})
		self.assertEqual(self.fake.committed, before)
		self.assertEqual(len(self.charges()), 2)
		self.assertEqual(len(self.alerts()), 1)

	def waiting_payment_of_another_key(self):
		form = self.iyzico.start_checkout(
			"team-a", "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d", Decimal("50.00"), terms_accepted=True
		)
		self.age(PAYMENT, form["conversation_id"])
		return form["conversation_id"]


class ReconcileEndpoint(ReconcilePaymentsAccessTests, ReconcileCase):
	pass


if __name__ == "__main__":
	unittest.main()
