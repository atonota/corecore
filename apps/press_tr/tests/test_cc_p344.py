# SPDX-License-Identifier: AGPL-3.0
"""CC-P344: YooKassa takes the payment of a team in Russia, in roubles and with a Mir card.

The tests call the product endpoints ``press_tr.api.billing.list_payment_methods``,
``press_tr.api.billing.start_plan_checkout`` and ``press_tr.api.billing.yookassa_webhook``.
A fake YooKassa server answers in the shape of the YooKassa API v3 (``POST /v3/payments`` and
``GET /v3/payments/{id}``). The tests never reach a payment company and use fake keys.

The notice signature is computed here: ``X-YooKassa-Signature: t=<seconds>,v1=<hex>``,
HMAC-SHA256 with the notice secret over ``<seconds>.<raw body>``.

- CC-P344-A: a customer in Russia pays in roubles. The payment goes to YooKassa.
- CC-P344-B: the same payment notice comes twice. The payment is processed once.
- CC-P344-C: a customer in Turkey pays. The payment still goes to iyzico.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p344.py' -v
"""

import copy
import hashlib
import hmac
import json
import secrets
import sys
import time
import unittest
import uuid
from decimal import Decimal

from iyzico_stubs import FakeResponse
from test_cc_p173 import DETAILS, OTHER_REQUEST_ID, PLAN, PLAN_PRICE
from test_cc_p357 import PaddleCase

YOOKASSA_URL = "https://api.yookassa.ru/v3"
# Fake values only. They are not YooKassa keys.
YOOKASSA_CONF = {
	"yookassa_shop_id": "100500",
	# Random fake values of each run.
	"yookassa_secret_key": secrets.token_hex(16),
	"yookassa_webhook_secret": secrets.token_hex(16),
}
# A wrong notice secret that the signature check must refuse.
OTHER_SECRET = secrets.token_hex(16)
PLAN_PRICE_RUB = Decimal("36000.00")
FAKE_PROVIDER = "press_tr.fake_payment_provider.FakePaymentProvider"


def sign(raw: bytes, secret=YOOKASSA_CONF["yookassa_webhook_secret"]) -> str:
	timestamp = int(time.time())
	digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
	return f"t={timestamp},v1={digest}"


class FakeYooKassa:
	"""A fake YooKassa API v3. Paid payments use a Mir card unless the test changes the method."""

	def __init__(self):
		self.payments, self.calls = {}, []
		self.status = "succeeded"
		self.method = {"type": "bank_card", "card": {"card_type": "Mir", "last4": "0004"}}

	def post(self, url, headers=None, auth=None, **options):
		body = json.loads(options["data"])
		self.calls.append(("POST", url.removeprefix(YOOKASSA_URL), body, headers, auth))
		key = headers["Idempotence-Key"]
		if key not in self.payments:
			self.payments[key] = {
				"id": f"2f0c{len(self.payments):04d}-000f-5000-9000-1edaf29243f2",
				"status": "pending",
				"paid": False,
				"amount": body["amount"],
				"confirmation": {
					"type": "redirect",
					"confirmation_url": "https://yoomoney.ru/checkout/payments/v2/contract?orderId=fake",
				},
				"metadata": body["metadata"],
			}
		return FakeResponse(copy.deepcopy(self.payments[key]))

	def get(self, url, auth=None, **_options):
		path = url.removeprefix(YOOKASSA_URL)
		self.calls.append(("GET", path, None, None, auth))
		for payment in self.payments.values():
			if path == f"/payments/{payment['id']}":
				answer = copy.deepcopy(payment)
				answer.update(status=self.status, paid=self.status == "succeeded", payment_method=self.method)
				paid = Decimal(answer["amount"]["value"])
				answer["income_amount"] = {"value": str(paid - Decimal("1260.00")), "currency": "RUB"}
				return FakeResponse(answer)
		return FakeResponse({"type": "error", "code": "not_found"}, 404)


class YooKassaCase(PaddleCase):
	def setUp(self):
		super().setUp()
		self.fake.conf.update(YOOKASSA_CONF)
		self.fake_frappe.conf = type(self.fake_frappe.conf)(**self.fake.conf)
		self.fake.records["PTR Plan Price"] = {
			"row-ru": {
				"parenttype": "Site Plan",
				"parentfield": "regional_prices",
				"parent": PLAN,
				"country_code": "RU",
				"currency_code": "RUB",
				"fixed_price": str(PLAN_PRICE_RUB),
			}
		}
		self.set_country("Russian Federation")
		self.yookassa_server = FakeYooKassa()
		requests = sys.modules["requests"]
		post, get = requests.post, requests.get

		def route(fake, other):
			return lambda url, **options: (fake if url.startswith(YOOKASSA_URL) else other)(url, **options)

		requests.post = route(self.yookassa_server.post, post)
		requests.get = route(self.yookassa_server.get, get)

	def checkout(self, key=None, **fields):
		return self.start(key=key or str(uuid.uuid4()), plan=PLAN, details=DETAILS, **fields)

	def notice(self, conversation_id, event="payment.succeeded"):
		record = self.payments()[conversation_id]
		payment = {"id": record["token"], "status": "succeeded", "metadata": {"conversation_id": conversation_id}}
		return json.dumps({"type": "notification", "event": event, "object": payment}).encode()

	def post_notice(self, raw, signature=None):
		self.fake.request.body = raw
		self.fake.request.headers = {"X-YooKassa-Signature": sign(raw) if signature is None else signature}
		return self.billing.yookassa_webhook()


class RussianCustomerPaysWithYooKassa(YooKassaCase):
	"""CC-P344-A: a customer in Russia pays in roubles. The payment goes to YooKassa."""

	def test_russia_lists_the_yookassa_card_method(self):
		answer = self.list_methods(market="RU")

		self.assertEqual(answer, {"market": "RU", "methods": [{"method": "card", "provider": "yookassa"}]})

	def test_rouble_payment_with_a_mir_card_goes_to_yookassa(self):
		form = self.checkout(market="RU", method="card")
		name = form["conversation_id"]

		self.assertTrue(form["payment_page_url"].startswith("https://yoomoney.ru/"))
		self.assertEqual(self.server.calls, [])
		self.assertEqual(self.paddle_server.calls, [])
		record = self.payments()[name]
		self.assertEqual((record["provider"], record["currency"]), ("yookassa", "RUB"))
		self.assertEqual(record["amount"], PLAN_PRICE_RUB)
		((_method, path, sent, headers, auth),) = self.yookassa_server.calls
		self.assertEqual(path, "/payments")
		self.assertEqual(auth, ("100500", YOOKASSA_CONF["yookassa_secret_key"]))
		self.assertEqual(headers["Idempotence-Key"], name)
		self.assertEqual(sent["amount"], {"value": "36000.00", "currency": "RUB"})
		# Without a Russian bank account only individuals pay, by card. Mir is a bank card.
		self.assertEqual(sent["payment_method_data"], {"type": "bank_card"})
		self.assertNotIn("buyer", json.dumps(sent))

		answer = self.post_notice(self.notice(name))

		self.assertEqual(answer, {"processed": True, "replayed": False, "status": "SUCCESS"})
		record = self.payments()[name]
		self.assertEqual((record["status"], record["amount_paid"]), ("SUCCESS", PLAN_PRICE_RUB))
		self.assertEqual(record["transaction_fee"], Decimal("1260.00"))
		(period,) = self.periods().values()
		self.assertEqual((period["team"], period["plan"], period["payment_record"]), ("team-a", PLAN, name))
		self.assertEqual(len(self.fake.mails), 1)

	def test_old_panel_request_of_a_russian_team_uses_yookassa(self):
		form = self.checkout()

		self.assertEqual(self.payments()[form["conversation_id"]]["provider"], "yookassa")
		self.assertEqual(self.server.calls, [])

	def test_legal_entity_payment_without_a_russian_bank_account_goes_to_review(self):
		form = self.checkout(market="RU", method="card")
		self.yookassa_server.method = {"type": "b2b_sberbank"}

		answer = self.post_notice(self.notice(form["conversation_id"]))

		self.assertEqual(answer["status"], "Review")
		self.assertEqual(self.periods(), {})

	def test_test_site_fake_provider_takes_roubles(self):
		self.fake.conf["payment_providers"] = json.dumps({"yookassa": FAKE_PROVIDER})
		self.fake_frappe.conf = type(self.fake_frappe.conf)(**self.fake.conf)

		form = self.checkout(market="RU", method="card")
		status = self.fake_provider.report_payment(form["conversation_id"])

		self.assertEqual(self.payments()[form["conversation_id"]]["currency"], "RUB")
		self.assertEqual(status, "SUCCESS")
		self.assertEqual(self.yookassa_server.calls, [])


class SameNoticeTwiceIsProcessedOnce(YooKassaCase):
	"""CC-P344-B: the same payment notice comes twice. The payment is processed once."""

	def test_same_notice_twice_opens_one_right(self):
		form = self.checkout(market="RU", method="card")
		raw = self.notice(form["conversation_id"])

		self.post_notice(raw)
		second = self.post_notice(raw)

		self.assertEqual(second, {"processed": True, "replayed": True})
		self.assertEqual(len([call for call in self.yookassa_server.calls if call[0] == "GET"]), 1)
		self.assertEqual(len(self.periods()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_unsigned_or_wrongly_signed_notice_is_refused(self):
		form = self.checkout(market="RU", method="card")
		raw = self.notice(form["conversation_id"])

		for signature in ("", "t=1,v1=" + "0" * 64, sign(raw, secret=OTHER_SECRET)):
			with self.subTest(signature=signature), self.assertRaises(self.iyzico.InvalidSignatureError):
				self.post_notice(raw, signature=signature)

		self.assertEqual(self.payments()[form["conversation_id"]]["status"], "Pending")
		self.assertEqual(self.periods(), {})

	def test_signed_notice_for_another_payment_is_refused(self):
		form = self.checkout(market="RU", method="card")
		other = self.checkout(key=OTHER_REQUEST_ID, market="RU", method="card")
		body = json.loads(self.notice(form["conversation_id"]))
		body["object"]["id"] = self.payments()[other["conversation_id"]]["token"]

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.post_notice(json.dumps(body).encode())

		self.assertEqual(self.periods(), {})


class TurkishCustomerStaysWithIyzico(YooKassaCase):
	"""CC-P344-C: a customer in Turkey pays. The payment still goes to iyzico."""

	def setUp(self):
		super().setUp()
		self.set_country("Türkiye")

	def test_turkey_payment_goes_to_iyzico(self):
		form = self.checkout(market="TR", method="card")

		self.assertEqual(len(self.initialize_calls()), 1)
		self.assertEqual(self.yookassa_server.calls, [])
		record = self.payments()[form["conversation_id"]]
		self.assertEqual((record.get("provider") or "iyzico", record["currency"]), ("iyzico", "TRY"))
		self.assertEqual(str(record["amount"]), PLAN_PRICE)

	def test_turkish_team_cannot_choose_yookassa(self):
		with self.assertRaises(self.providers.PaymentMarketMismatchError):
			self.checkout(market="RU", method="card")

		self.assertEqual(self.yookassa_server.calls, [])
		self.assertEqual(self.payments(), {})


if __name__ == "__main__":
	unittest.main()
