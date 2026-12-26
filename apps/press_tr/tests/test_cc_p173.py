# SPDX-License-Identifier: AGPL-3.0
"""CC-P173: a team admin starts a plan payment and reads its status.

The tests call the product endpoints ``press_tr.api.billing.start_plan_checkout`` and
``press_tr.api.billing.get_checkout_status``. A fake iyzico server stands in for iyzico, with
fake keys only. No card data is sent or stored: iyzico's own page asks for the card.

The team check of every team endpoint (``press_identity.customer.team_admin``) needs Press. A
small stand-in keeps its rules here: a signed-in session, an owner or admin of the team, and no
request field outside the allowed list.

The expected values come from the task and from ``contracts/idempotency.md`` sections 1, 2 and 8.
"""

import sys
import unittest
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from iyzico_stubs import FakeFrappe, FakeIyzico, load, load_file
from test_iyzico_webhook import BASE_URL, CONF

PlanCheckoutAccessTests = load_file("press_tr/api/test_billing.py").PlanCheckoutAccessTests

REQUEST_ID = "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b"
OTHER_REQUEST_ID = "6f7a8b9c-0d1e-4f2a-9b3c-4d5e6f7a8b9c"
PAYMENT = "PTR Iyzico Payment Record"
PLAN = "press-tr-starter"
# The lira price on the Site Plan record. The panel never decides it.
PLAN_PRICE = "16000.00"
DETAILS = {
	"buyer": {"id": "buyer-1", "name": "Test", "surname": "Customer", "email": "owner@example.test"},
	"callbackUrl": "https://panel.example.test/billing/return",
}


class FakeCustomer:
	"""Stands in for ``press_tr.press_identity.customer`` with the same rules."""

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


class PlanCheckoutCase(unittest.TestCase):
	PLAN = PLAN
	PAYMENT = PAYMENT

	def setUp(self):
		self.fake = FakeFrappe(CONF | {"platform_panel_url": "https://panel.example.test"})
		self.fake.records["Site Plan"] = {
			PLAN: {"enabled": 1, "price_try": Decimal(PLAN_PRICE), "price_usd": 400},
			"press-tr-growth": {"enabled": 1, "price_try": Decimal("30000.00"), "price_usd": 750},
		}
		self.fake.commit()
		self.server = FakeIyzico(BASE_URL)
		self.customer = FakeCustomer()
		patcher = patch.dict(sys.modules, {"press_tr.press_identity.customer": self.customer.module()})
		patcher.start()
		self.addCleanup(patcher.stop)
		(self.billing,) = load(self, self.fake, self.server, "press_tr.api.billing")
		self.fake_frappe = sys.modules["frappe"]
		self.iyzico = sys.modules["press_tr.iyzico"]

	def start(self, key=REQUEST_ID, **fields):
		# CC-P214: a payment needs the accepted contract texts. The panel sends the box.
		fields.setdefault("terms_accepted", True)
		self.customer.form = dict(fields)
		self.fake.request.headers = {"Idempotency-Key": key} if key else {}
		return self.billing.start_plan_checkout(**fields)

	def status(self, conversation_id):
		self.customer.form = {"conversation_id": conversation_id}
		return self.billing.get_checkout_status(conversation_id=conversation_id)

	def payments(self):
		return self.fake.committed.get(PAYMENT, {})

	def initialize_calls(self):
		return [body for path, body, _headers in self.server.calls if path == FakeIyzico.INITIALIZE]


class Access(PlanCheckoutAccessTests, PlanCheckoutCase):
	pass


class AdminStartsPlanCheckout(PlanCheckoutCase):
	"""CC-P173-A: a team admin picks a plan and starts the payment."""

	def test_admin_gets_the_form_and_one_payment_record(self):
		form = self.start(plan=PLAN, details=DETAILS)

		self.assertTrue(form["token"])
		self.assertTrue(form["payment_page_url"].startswith("https://sandbox-cpp.iyzipay.com"))
		self.assertEqual(form["status"], "Pending")
		record = self.payments()[form["conversation_id"]]
		self.assertEqual(record["team"], "team-a")
		self.assertEqual(record["plan"], PLAN)
		self.assertEqual(record["idempotency_key"], REQUEST_ID)
		self.assertEqual(record["status"], "Pending")
		self.assertEqual(record["token"], form["token"])
		(sent,) = self.initialize_calls()
		self.assertEqual(sent["buyer"], DETAILS["buyer"])
		self.assertEqual(sent["callbackUrl"], DETAILS["callbackUrl"])
		self.assertEqual([line["id"] for line in sent["basketItems"]], [PLAN])

	def test_status_shows_the_last_state_of_the_payment(self):
		form = self.start(plan=PLAN)
		self.assertEqual(
			self.status(form["conversation_id"]),
			{
				"conversation_id": form["conversation_id"],
				"status": "Pending",
				"plan": PLAN,
				"amount": PLAN_PRICE,
				"currency": "TRY",
			},
		)
		# iyzico's notification settles the payment. The status then shows the new state.
		self.iyzico.settle_payment(form["token"], form["conversation_id"])
		self.assertEqual(self.status(form["conversation_id"])["status"], "SUCCESS")

	def test_status_of_unknown_payment_is_not_found(self):
		with self.assertRaises(self.fake_frappe.DoesNotExistError):
			self.status("conv-9999")

	def test_missing_key_is_refused(self):
		with self.assertRaises(self.iyzico.IdempotencyKeyMissingError):
			self.start(key=None, plan=PLAN)
		self.assertEqual(self.payments(), {})

	def test_plan_that_is_not_sold_online_is_refused(self):
		self.fake.records["Site Plan"]["press-tr-enterprise"] = {"enabled": 1, "price_try": 0}
		for plan in ("press-tr-enterprise", "press-tr-trial", "no-such-plan"):
			with self.subTest(plan=plan), self.assertRaises(self.iyzico.PaymentMismatchError):
				self.start(plan=plan)
		self.assertEqual(self.initialize_calls(), [])

	def test_closed_or_unpriced_plan_is_refused(self):
		for values in ({"enabled": 0, "price_try": Decimal(PLAN_PRICE)}, {"enabled": 1, "price_try": 0}):
			self.fake.records["Site Plan"][PLAN] = values
			with self.subTest(values=values), self.assertRaises(self.iyzico.PaymentMismatchError):
				self.start(plan=PLAN)
		self.assertEqual(self.initialize_calls(), [])

	def test_return_address_outside_the_panel_is_refused(self):
		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.start(plan=PLAN, details={"callbackUrl": "https://attacker.example.test/return"})
		self.assertEqual(self.initialize_calls(), [])


class ServerPriceWins(PlanCheckoutCase):
	"""CC-P173-B: the request carries another amount. The server uses the plan record price."""

	def test_amount_in_the_request_is_ignored(self):
		form = self.start(plan=PLAN, amount="1.00")

		self.assertEqual(self.payments()[form["conversation_id"]]["amount"], Decimal(PLAN_PRICE))
		(sent,) = self.initialize_calls()
		self.assertEqual(sent["price"], PLAN_PRICE)
		self.assertEqual(sent["paidPrice"], PLAN_PRICE)
		self.assertEqual(sent["basketItems"][0]["price"], PLAN_PRICE)

	def test_price_fields_in_the_details_are_ignored(self):
		details = {**DETAILS, "price": "1.00", "paidPrice": "1.00", "currency": "USD", "basketItems": []}
		self.start(plan=PLAN, details=details)

		(sent,) = self.initialize_calls()
		self.assertEqual((sent["price"], sent["paidPrice"], sent["currency"]), (PLAN_PRICE, PLAN_PRICE, "TRY"))
		self.assertEqual([line["id"] for line in sent["basketItems"]], [PLAN])


class SameKeyTwice(PlanCheckoutCase):
	"""CC-P173-C: two requests with the same key make one payment record and one form."""

	def test_same_key_returns_the_same_form_and_one_record(self):
		first = self.start(plan=PLAN, details=DETAILS)
		second = self.start(plan=PLAN, details=DETAILS, amount="1.00")

		self.assertEqual(second, first)
		self.assertEqual(len(self.payments()), 1)
		self.assertEqual(len(self.initialize_calls()), 1)

	def test_same_key_after_a_price_change_keeps_the_first_price(self):
		first = self.start(plan=PLAN)
		self.fake.records["Site Plan"][PLAN]["price_try"] = Decimal("17000.00")

		self.assertEqual(self.start(plan=PLAN), first)
		self.assertEqual(len(self.payments()), 1)

	def test_same_key_with_another_plan_is_refused(self):
		self.start(plan=PLAN)
		with self.assertRaises(self.iyzico.IdempotencyKeyReusedError):
			self.start(plan="press-tr-growth")
		self.assertEqual(len(self.payments()), 1)

	def test_a_new_key_opens_a_new_payment(self):
		self.start(plan=PLAN)
		self.start(key=OTHER_REQUEST_ID, plan=PLAN)
		self.assertEqual(len(self.payments()), 2)


if __name__ == "__main__":
	unittest.main()
