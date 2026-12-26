# SPDX-License-Identifier: AGPL-3.0
"""CC-17: a verified plan payment activates the chosen plan for one period, once.

The tests call the product entry point ``press_tr.api.billing.iyzico_webhook``, the endpoint
iyzico calls. A fake iyzico server stands in for iyzico. The tests never reach iyzico and use
fake keys only. No card data is sent or stored.

The fake keys and the signature helper come from the AJA-1753 tests. The helper signs from
iyzico's documented format, not from the code under test.
"""

import json
import sys
import unittest
from datetime import date
from decimal import Decimal

from iyzico_stubs import FakeFrappe, FakeIyzico, load
from test_iyzico_webhook import BASE_URL, CONF, sign

REQUEST_ID = "7c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f"
PERIOD = "PTR Subscription Period"
PAYMENT = "PTR Iyzico Payment Record"
PLAN = "press-tr-starter"
# The plan price in Turkish lira that the checkout asked for.
PRICE = "16000.00"


def notification(token, conversation_id, reference="ref-cc17"):
	return {
		"iyziEventType": "CHECKOUT_FORM_AUTH",
		"iyziEventTime": 1796047200000,
		"iyziReferenceCode": reference,
		"iyziPaymentId": "pay-1",
		"token": token,
		"paymentConversationId": conversation_id,
		"merchantId": "fake-merchant",
		"status": "SUCCESS",
	}


class PlanPaymentCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF)
		self.server = FakeIyzico(BASE_URL)
		(self.billing,) = load(self, self.fake, self.server, "press_tr.api.billing")
		self.iyzico = sys.modules["press_tr.iyzico"]

	def checkout(self, plan=PLAN, amount=PRICE):
		return self.iyzico.start_checkout("team-a", REQUEST_ID, Decimal(amount), plan=plan, terms_accepted=True)

	def post_webhook(self, body, signature=None):
		self.fake.request.body = json.dumps(body).encode()
		self.fake.request.headers = {"X-IYZ-SIGNATURE-V3": sign(body) if signature is None else signature}
		return self.billing.iyzico_webhook()

	def periods(self):
		return list(self.fake.committed.get(PERIOD, {}).values())

	def credits(self):
		return list(self.fake.committed.get("Balance Transaction", {}).values())


class SamePaymentTwice(PlanPaymentCase):
	"""CC-17-A: the same verified payment sent twice activates the plan for one period."""

	def test_same_verified_payment_twice_activates_one_period(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"])

		self.assertEqual(self.post_webhook(body), {"processed": True, "replayed": False})
		self.assertEqual(self.post_webhook(body), {"processed": True, "replayed": True})
		# iyzico may also send the same payment with a new notification code.
		self.post_webhook(notification(form["token"], form["conversation_id"], reference="ref-cc17-2"))

		periods = self.periods()
		self.assertEqual(len(periods), 1)
		period = periods[0]
		self.assertEqual(period["team"], "team-a")
		self.assertEqual(period["plan"], PLAN)
		self.assertEqual(period["payment_record"], form["conversation_id"])
		self.assertEqual(period["payment_id"], "pay-1")
		self.assertEqual(period["period_start"], date(2026, 11, 30))
		self.assertEqual(period["period_end"], date(2026, 12, 29))
		self.assertEqual(self.fake.committed[PAYMENT][form["conversation_id"]]["status"], "SUCCESS")
		# The payment buys the plan period. It is not also added as credit.
		self.assertEqual(self.credits(), [])
		self.assertEqual(len(self.fake.mails), 1)

	def test_checkout_sends_the_plan_as_the_basket_item(self):
		form = self.checkout()
		initialize = [body for path, body, _headers in self.server.calls if path == FakeIyzico.INITIALIZE]
		self.assertEqual(len(initialize), 1)
		self.assertEqual([line["id"] for line in initialize[0]["basketItems"]], [PLAN])
		self.assertEqual(initialize[0]["basketItems"][0]["price"], PRICE)
		self.assertEqual(self.fake.committed[PAYMENT][form["conversation_id"]]["plan"], PLAN)

	def test_plan_that_is_not_sold_online_is_refused(self):
		for plan in ("press-tr-enterprise", "press-tr-trial", "no-such-plan"):
			with self.assertRaises(self.iyzico.PaymentMismatchError):
				self.checkout(plan=plan)
		self.assertEqual(self.server.count(FakeIyzico.INITIALIZE), 0)

	def test_same_key_with_another_plan_is_refused(self):
		self.checkout()
		with self.assertRaises(self.iyzico.IdempotencyKeyReusedError):
			self.checkout(plan="press-tr-growth")


class MismatchedPayment(PlanPaymentCase):
	"""CC-17-B: a notification that is not verified or carries another amount gives nothing."""

	def test_payment_with_another_amount_gives_no_period(self):
		form = self.checkout()
		self.server.forms[form["token"]]["paidPrice"] = "1.00"

		self.post_webhook(notification(form["token"], form["conversation_id"]))

		self.assertEqual(self.periods(), [])
		self.assertEqual(self.credits(), [])
		self.assertEqual(self.fake.mails, [])
		self.assertEqual(self.fake.committed[PAYMENT][form["conversation_id"]]["status"], "Review")

	def test_payment_for_another_plan_gives_no_period(self):
		form = self.checkout()
		self.server.forms[form["token"]]["itemIds"] = ["press-tr-growth"]

		self.post_webhook(notification(form["token"], form["conversation_id"]))

		self.assertEqual(self.periods(), [])
		self.assertEqual(self.fake.committed[PAYMENT][form["conversation_id"]]["status"], "Review")

	def test_payment_in_another_currency_gives_no_period(self):
		form = self.checkout()
		self.server.forms[form["token"]]["currency"] = "USD"

		self.post_webhook(notification(form["token"], form["conversation_id"]))

		self.assertEqual(self.periods(), [])

	def test_unverified_notification_gives_no_period(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"])

		with self.assertRaises(self.iyzico.InvalidSignatureError):
			self.post_webhook(body, signature="0" * 64)

		self.assertEqual(self.periods(), [])
		self.assertEqual(self.server.count(FakeIyzico.RETRIEVE), 0)


if __name__ == "__main__":
	unittest.main()
