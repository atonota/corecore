# SPDX-License-Identifier: AGPL-3.0
"""CC-P209: the payment form shows the installment options of a plan for a card.

The tests call the product entry point ``press_tr.api.billing.get_installment_options``. A fake
iyzico server answers ``POST /payment/iyzipos/installment`` with fake keys only. The request
carries only the first six digits of the card. The price comes from the "Site Plan" record.

Acceptance criteria:
- CC-P209-A: The user sends a plan and a card prefix. Expected: the installment list returns with
  the total and the monthly amount of each installment count.
- CC-P209-B: The fake iyzico server fails. Expected: the server returns the single installment
  option and records the error.
"""

import sys
import unittest
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from iyzico_stubs import FakeFrappe, FakeIyzico, FakeResponse, FakeTimeout, load
from test_iyzico_webhook import BASE_URL, CONF

PLAN = "press-tr-starter"
PLAN_PRICE = "16000.00"
CARD_PREFIX = "552879"
INSTALLMENT_PATH = "/payment/iyzipos/installment"
# Made-up bank terms: the total grows with the installment count.
RATES = {1: Decimal("1.0000"), 2: Decimal("1.0300"), 3: Decimal("1.0450"), 6: Decimal("1.0900")}


class FakeInstallmentIyzico(FakeIyzico):
	"""The fake iyzico server with the installment information endpoint."""

	def __init__(self, base_url):
		super().__init__(base_url)
		self.installment_answer = None
		self.installment_down = False

	def post(self, url, headers=None, **options):
		path = url.removeprefix(self.base_url)
		if path != INSTALLMENT_PATH:
			return super().post(url, headers=headers, **options)
		import json

		body = json.loads(options["data"])
		self.calls.append((path, body, headers or {}))
		if self.installment_down:
			raise FakeTimeout("connect timed out")
		if self.installment_answer is not None:
			return self.installment_answer
		price = Decimal(body["price"])
		prices = []
		for count, rate in RATES.items():
			total = (price * rate).quantize(Decimal("0.01"))
			prices.append(
				{
					"installmentNumber": count,
					"totalPrice": str(total),
					"installmentPrice": str((total / count).quantize(Decimal("0.01"))),
				}
			)
		return FakeResponse(
			{
				"status": "success",
				"locale": body.get("locale"),
				"conversationId": body.get("conversationId"),
				"installmentDetails": [
					{
						"binNumber": body["binNumber"],
						"price": body["price"],
						"cardType": "CREDIT_CARD",
						"cardAssociation": "MASTER_CARD",
						"cardFamilyName": "Example Family",
						"bankName": "Example Bank",
						"installmentPrices": prices,
					}
				],
			}
		)

	def installment_calls(self):
		return [body for path, body, _headers in self.calls if path == INSTALLMENT_PATH]


class FakeCustomer:
	"""Stands in for ``press_tr.press_identity.customer`` with its session and role rules."""

	def __init__(self):
		self.signed_in = True
		self.admin = True
		self.team = "team-a"
		self.form = {}
		self.limits = []

	def team_admin(self, allowed_fields):
		if not self.signed_in or set(self.form) - {"cmd", *allowed_fields} or not self.admin:
			raise PermissionError("Only the team owner or an admin can do this.")
		return SimpleNamespace(name=self.team)

	def limit_user_requests(self, command, limit, seconds):
		self.limits.append((command, limit, seconds))

	def module(self):
		module = ModuleType("press_tr.press_identity.customer")
		module.team_admin = self.team_admin
		module.limit_user_requests = self.limit_user_requests
		return module


class InstallmentCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF)
		self.fake.records["Site Plan"] = {
			PLAN: {"enabled": 1, "price_try": Decimal(PLAN_PRICE), "price_usd": 400},
		}
		self.fake.commit()
		self.server = FakeInstallmentIyzico(BASE_URL)
		self.customer = FakeCustomer()
		patcher = patch.dict(sys.modules, {"press_tr.press_identity.customer": self.customer.module()})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.iyzico, self.billing = load(
			self, self.fake, self.server, "press_tr.iyzico", "press_tr.api.billing"
		)
		self.fake_frappe = sys.modules["frappe"]

	def options(self, extra_form=None, **fields):
		payload = {"plan": PLAN, "card_prefix": CARD_PREFIX, **fields}
		# Frappe passes only the named arguments. Other form fields stay in the request form.
		self.customer.form = {**payload, **(extra_form or {})}
		return self.billing.get_installment_options(**payload)


class InstallmentList(InstallmentCase):
	"""CC-P209-A: a plan and a card prefix return the installment list."""

	def test_cc_p209_a_plan_and_card_prefix_return_installment_list(self):
		answer = self.options()

		(request,) = self.server.installment_calls()
		self.assertEqual(request["binNumber"], CARD_PREFIX)
		# The price is the "Site Plan" price, not a number of the client.
		self.assertEqual(request["price"], PLAN_PRICE)
		self.assertEqual(answer["plan"], PLAN)
		self.assertEqual(answer["price"], PLAN_PRICE)
		self.assertEqual(answer["currency"], "TRY")
		self.assertFalse(answer["fallback"])
		self.assertEqual(
			answer["installments"],
			[
				{"installment_count": 1, "total_amount": "16000.00", "monthly_amount": "16000.00"},
				{"installment_count": 2, "total_amount": "16480.00", "monthly_amount": "8240.00"},
				{"installment_count": 3, "total_amount": "16720.00", "monthly_amount": "5573.33"},
				{"installment_count": 6, "total_amount": "17440.00", "monthly_amount": "2906.67"},
			],
		)
		self.assertEqual(self.fake.errors, [])
		self.assertEqual(self.customer.limits, [("press_tr.api.billing.get_installment_options", 120, 3600)])

	def test_price_change_of_the_plan_reaches_iyzico(self):
		self.fake.records["Site Plan"][PLAN]["price_try"] = Decimal("18000.00")

		answer = self.options()

		self.assertEqual(self.server.installment_calls()[0]["price"], "18000.00")
		self.assertEqual(answer["installments"][0]["total_amount"], "18000.00")

	def test_amount_of_the_client_is_refused(self):
		with self.assertRaises(PermissionError):
			self.options(extra_form={"amount": "1.00"})

		self.assertEqual(self.server.installment_calls(), [])

	def test_full_card_number_is_refused_and_not_sent(self):
		for prefix in ("5528790000000008", "55287", "55287a", 552879, None):
			with self.subTest(prefix=prefix), self.assertRaises(self.iyzico.PaymentMismatchError):
				self.options(card_prefix=prefix)

		self.assertEqual(self.server.installment_calls(), [])

	def test_plan_that_cannot_be_paid_is_refused(self):
		self.fake.records["Site Plan"][PLAN]["enabled"] = 0

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.options()

		self.assertEqual(self.server.installment_calls(), [])

	def test_guest_is_refused(self):
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.options()

		self.assertEqual(self.server.installment_calls(), [])

	def test_member_without_admin_role_is_refused(self):
		self.customer.admin = False

		with self.assertRaises(PermissionError):
			self.options()

		self.assertEqual(self.server.installment_calls(), [])


class InstallmentFallback(InstallmentCase):
	"""CC-P209-B: an iyzico error gives the single installment option and an error log."""

	SINGLE: ClassVar[list[dict]] = [
		{"installment_count": 1, "total_amount": PLAN_PRICE, "monthly_amount": PLAN_PRICE}
	]

	def assert_single_option(self, answer):
		self.assertTrue(answer["fallback"])
		self.assertEqual(answer["price"], PLAN_PRICE)
		self.assertEqual(answer["installments"], self.SINGLE)
		self.assertEqual(self.fake.errors, ["iyzico installment lookup failed"])

	def test_cc_p209_b_iyzico_error_returns_single_installment_and_logs(self):
		self.server.installment_answer = FakeResponse(
			{"status": "failure", "errorCode": "5000", "errorMessage": "System error"}
		)

		answer = self.options()

		self.assertEqual(len(self.server.installment_calls()), 1)
		self.assert_single_option(answer)

	def test_lost_answer_returns_single_installment_and_logs(self):
		self.server.installment_down = True

		self.assert_single_option(self.options())

	def test_http_error_returns_single_installment_and_logs(self):
		self.server.installment_answer = FakeResponse({"status": "failure"}, 500)

		self.assert_single_option(self.options())

	def test_broken_answer_returns_single_installment_and_logs(self):
		for details in (None, [], [{"installmentPrices": [{"installmentNumber": "x"}]}]):
			with self.subTest(details=details):
				self.fake.errors.clear()
				self.server.installment_answer = FakeResponse(
					{"status": "success", "installmentDetails": details}
				)
				self.assert_single_option(self.options())


if __name__ == "__main__":
	unittest.main()
