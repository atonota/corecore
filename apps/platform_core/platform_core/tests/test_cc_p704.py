# SPDX-License-Identifier: MIT
"""CC-P704: a paid webshop payment turns into one order of its cart.

- CC-P704-A: a sample payment is paid. Its notification opens one order bound to the cart. A
  repeated notification returns the same order and opens no second one.
- CC-P704-B: while the payment is not paid, no order is placed, so no delivery starts.

The test enters through `current_cart()`, the product entry point. The payment status is read
again from the sample payment provider through `platform_core.sdk.payments`; the notification is
never trusted. Frappe is a local stand-in with one trial site. Nothing calls the network.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p704 -v)
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from platform_core.sdk import cart, fake_providers, payments
from platform_core.sdk.fake_providers import FakeCart
from platform_core.tests.test_cc_p419 import PAYMENT_HOOKS, PaymentCase, SiteFrappe

CART_PATH = "platform_core.sdk.fake_providers.FakeCart"
ALICE = "alice@cc-p704.example.test"
MODULE = "sample_shop"


class ShopSite(SiteFrappe):
	"""A trial site with a sample payment provider and a sample webshop cart."""

	def __init__(self, user):
		super().__init__("TR", PAYMENT_HOOKS)
		self.session = SimpleNamespace(user=user)

	def get_hooks(self, name, default=None, app_name=None):
		if name == cart.PROVIDER_HOOK:
			return [CART_PATH]
		return super().get_hooks(name, default, app_name)


class TestCCP704PaidOrder(PaymentCase):
	def setUp(self):
		super().setUp()
		FakeCart.reset()
		self.addCleanup(FakeCart.reset)
		FakeCart.customers[ALICE] = "Demo Alice"
		for cart_id in ("cart-alice", "cart-alice-2"):
			FakeCart.carts[cart_id] = {"customer": "Demo Alice", "lines": {"ITEM-1": "2"}}
		self.shop = ShopSite(ALICE)
		self.payment = self.start(self.shop)["payment"]

	def set_status(self, status):
		[provider_payment] = fake_providers.FakePayment.ledger.values()
		provider_payment["status"] = status

	def notify(self, cart_id="cart-alice"):
		def place():
			return cart.current_cart().place_paid_order(cart_id, module=MODULE, payment=self.payment)

		return self.call(self.shop, place)

	def test_cc_p704_a_paid_payment_opens_one_order_for_repeated_notifications(self):
		self.set_status("paid")

		first = self.notify()
		again = self.notify()

		self.assertEqual(first.cart_id, "cart-alice")
		self.assertFalse(first.replayed)
		self.assertTrue(again.replayed)
		self.assertEqual(again.order, first.order)
		self.assertEqual([call[0] for call in FakeCart.calls], ["place_order"])
		self.assertEqual(len(FakeCart.orders), 1)
		# The same payment cannot pay for a second cart.
		with self.assertRaises(cart.IdempotencyKeyReusedError):
			self.notify("cart-alice-2")
		self.assertEqual(len(FakeCart.orders), 1)

	def test_cc_p704_b_unsettled_payment_places_no_order(self):
		for status in ("pending", "failed", "cancelled", "refunded"):
			self.set_status(status)
			with self.subTest(status=status):
				with self.assertRaises(cart.PaymentNotSettledError) as caught:
					self.notify()
				self.assertEqual(caught.exception.reason, "payment_not_settled")
		self.payment = "unknown-payment"
		with self.assertRaises(payments.PaymentNotFoundError):
			self.notify()
		self.assertEqual(FakeCart.orders, {})
		self.assertEqual(FakeCart.calls, [])


if __name__ == "__main__":
	unittest.main()
