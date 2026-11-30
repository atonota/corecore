"""AJA-1753: a repeated iyzico notification makes one charge (G-125, SA-6, SA-11).

The expected behaviour comes from ``contracts/idempotency.md`` section 8. The tests use a fake
iyzico server and fake keys. They never reach iyzico. The evidence is the number of payment
records, the number of credit entries, the credit amount and the number of emails sent.

The signature is computed here from iyzico's documented format, not from the code under test:
HMAC-SHA256 with the secret key over secret key, ``iyziEventType``, ``iyziPaymentId``, ``token``,
``paymentConversationId`` and ``status``, hex encoded, in the ``X-IYZ-SIGNATURE-V3`` header.
"""

import hashlib
import hmac
import json
import unittest
from decimal import Decimal

from iyzico_stubs import FakeFrappe, FakeIyzico, load

BASE_URL = "https://sandbox-api.iyzipay.com"
# Fake values only. They are not iyzico keys.
CONF = {
	"iyzico_api_key": "sandbox-fake-api-key",
	"iyzico_secret_key": "sandbox-fake-secret-key",
	"iyzico_base_url": BASE_URL,
}
KEY = "3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b"
PAYMENT = "PTR Iyzico Payment Record"
WEBHOOK = "PTR Iyzico Webhook Log"


def sign(body, secret=CONF["iyzico_secret_key"]):
	message = (
		secret
		+ body["iyziEventType"]
		+ body["iyziPaymentId"]
		+ body["token"]
		+ body["paymentConversationId"]
		+ body["status"]
	)
	return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def notification(token, conversation_id, reference="ref-1", status="SUCCESS"):
	return {
		"iyziEventType": "CHECKOUT_FORM_AUTH",
		"iyziEventTime": 1796047200000,
		"iyziReferenceCode": reference,
		"iyziPaymentId": "pay-1",
		"token": token,
		"paymentConversationId": conversation_id,
		"merchantId": "fake-merchant",
		"status": status,
	}


class IyzicoCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF)
		self.server = FakeIyzico(BASE_URL)
		(self.iyzico,) = load(self, self.fake, self.server, "press_tr.iyzico")

	def checkout(self, amount="100.00"):
		return self.iyzico.start_checkout("team-a", KEY, Decimal(amount))

	def deliver(self, body, signature=None):
		raw = json.dumps(body).encode()
		return self.iyzico.handle_notification(raw, sign(body) if signature is None else signature)

	def charges(self):
		return list(self.fake.records.get("Balance Transaction", {}).values())

	def payments(self):
		return self.fake.records.get(PAYMENT, {})


class RepeatedNotification(IyzicoCase):
	def test_same_notification_twice_makes_one_charge(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"])

		self.deliver(body)
		replay = self.deliver(body)

		self.assertTrue(replay["replayed"])
		self.assertEqual(len(self.payments()), 1)
		self.assertEqual(len(self.charges()), 1)
		self.assertEqual(self.charges()[0]["amount"], Decimal("100.00"))
		self.assertEqual(len(self.fake.mails), 1)
		self.assertEqual(self.fake.mails[0]["recipients"], ["owner@example.test"])
		log = self.fake.records[WEBHOOK]["ref-1"]
		self.assertEqual(log["processed"], 1)

	def test_new_reference_for_a_settled_payment_charges_nothing(self):
		form = self.checkout()
		self.deliver(notification(form["token"], form["conversation_id"], reference="ref-1"))
		self.deliver(notification(form["token"], form["conversation_id"], reference="ref-2"))

		self.assertEqual(len(self.charges()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_replay_does_not_rewrite_the_sa11_fields(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"])
		self.deliver(body)
		record = self.payments()[form["conversation_id"]]
		first = {field: record[field] for field in self.iyzico.SA11_FIELDS}
		self.assertEqual(first["amount_paid"], Decimal("100.00"))
		self.assertEqual(first["transaction_fee"], Decimal("2.75"))
		self.assertEqual(first["transaction_net"], Decimal("97.25"))

		self.server.forms[form["token"]]["paidPrice"] = "999.00"
		self.deliver(notification(form["token"], form["conversation_id"], reference="ref-2"))

		record = self.payments()[form["conversation_id"]]
		self.assertEqual({field: record[field] for field in self.iyzico.SA11_FIELDS}, first)


class TwoTabsLostAnswer(IyzicoCase):
	def test_two_tabs_lost_answer_and_repeated_notification(self):
		self.server.lose_next_initialize = True
		with self.assertRaises(self.iyzico.IyzicoUnavailableError):
			self.checkout()
		self.assertEqual(len(self.payments()), 1)

		# The second tab sends the same key. The record exists without a token.
		form = self.checkout()
		self.assertEqual(len(self.payments()), 1)
		self.assertEqual(self.server.count(FakeIyzico.INITIALIZE), 2)
		initialize = [body for path, body, _headers in self.server.calls if path == FakeIyzico.INITIALIZE]
		self.assertEqual(initialize[0]["conversationId"], initialize[1]["conversationId"])

		# The first tab retries too. It gets the same form, iyzico is not called again.
		again = self.checkout()
		self.assertEqual(again, form)
		self.assertEqual(self.server.count(FakeIyzico.INITIALIZE), 2)

		body = notification(form["token"], form["conversation_id"])
		self.deliver(body)
		self.deliver(body)

		self.assertEqual(len(self.payments()), 1)
		self.assertEqual(len(self.charges()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_second_tab_that_inserts_first_wins(self):
		first = self.checkout()
		self.fake.hide_next_lookup = True
		second = self.checkout()
		self.assertEqual(second, first)
		self.assertEqual(len(self.payments()), 1)

	def test_same_key_with_another_amount_is_refused(self):
		self.checkout("100.00")
		with self.assertRaises(self.iyzico.IdempotencyKeyReusedError):
			self.checkout("250.00")
		self.assertEqual(len(self.payments()), 1)


class Signature(IyzicoCase):
	def test_wrong_signature_is_refused(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"])
		wrong = sign(body, secret="not-the-secret")

		with self.assertRaises(self.iyzico.InvalidSignatureError):
			self.deliver(body, signature=wrong)
		with self.assertRaises(self.iyzico.InvalidSignatureError):
			self.deliver(body, signature="")

		self.assertEqual(self.fake.records.get(WEBHOOK, {}), {})
		self.assertEqual(self.server.count(FakeIyzico.RETRIEVE), 0)
		self.assertEqual(self.charges(), [])

	def test_changed_body_is_refused(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"], status="FAILURE")
		signature = sign(body)
		body["status"] = "SUCCESS"

		with self.assertRaises(self.iyzico.InvalidSignatureError):
			self.deliver(body, signature=signature)
		self.assertEqual(self.charges(), [])


class ServerSideQuery(IyzicoCase):
	def test_charge_only_after_success_from_the_server_side_query(self):
		form = self.checkout()
		self.server.payment_status = "FAILURE"

		self.deliver(notification(form["token"], form["conversation_id"]))

		self.assertEqual(self.server.count(FakeIyzico.RETRIEVE), 1)
		self.assertEqual(self.charges(), [])
		self.assertEqual(self.fake.mails, [])
		self.assertEqual(self.payments()[form["conversation_id"]]["status"], "Failed")

	def test_query_down_leaves_the_notification_unprocessed(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"])
		self.server.retrieve_down = True

		with self.assertRaises(self.iyzico.IyzicoUnavailableError):
			self.deliver(body)
		self.assertEqual(self.charges(), [])
		self.assertEqual(self.fake.records[WEBHOOK]["ref-1"]["processed"], 0)

		# iyzico sends the notification again. Now the query works.
		self.server.retrieve_down = False
		self.deliver(body)
		self.assertEqual(len(self.charges()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_success_in_the_notification_alone_charges_nothing(self):
		form = self.checkout()
		self.server.payment_status = "INIT_THREEDS"

		self.deliver(notification(form["token"], form["conversation_id"], status="SUCCESS"))

		self.assertEqual(self.server.count(FakeIyzico.RETRIEVE), 1)
		self.assertEqual(self.charges(), [])

	def test_amount_mismatch_charges_nothing(self):
		form = self.checkout()
		self.server.forms[form["token"]]["paidPrice"] = "1.00"

		self.deliver(notification(form["token"], form["conversation_id"]))

		self.assertEqual(self.charges(), [])
		self.assertEqual(self.fake.mails, [])

	def test_conversation_id_mismatch_is_refused(self):
		form = self.checkout()
		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.deliver(notification(form["token"], "another-conversation"))
		self.assertEqual(self.server.count(FakeIyzico.RETRIEVE), 0)
		self.assertEqual(self.charges(), [])

	def test_failed_charge_rolls_back_and_stays_unprocessed(self):
		form = self.checkout()
		body = notification(form["token"], form["conversation_id"])
		original = self.fake.allocate_credit

		def broken(*args):
			original(*args)
			raise RuntimeError("ledger down")

		self.fake.allocate_credit = broken
		with self.assertRaises(RuntimeError):
			self.deliver(body)
		self.assertEqual(self.charges(), [])
		self.assertEqual(self.fake.mails, [])
		self.assertEqual(self.fake.records[WEBHOOK]["ref-1"]["processed"], 0)
		self.assertEqual(self.payments()[form["conversation_id"]]["status"], "Pending")

		self.fake.allocate_credit = original
		self.deliver(body)
		self.assertEqual(len(self.charges()), 1)


if __name__ == "__main__":
	unittest.main()
