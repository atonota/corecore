# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.webshop` (CC-P787).

A guest and a customer with someone else's cart open no order. Stock and the coupon stay untouched.
"""

from __future__ import annotations

import unittest

from platform_core.sdk import cart
from platform_core.tests.test_cc_p786 import BOB
from platform_core.tests.test_cc_p787 import KEY, OrderingWebshop


class TestWebshopEndpointAccess(unittest.TestCase):
	"""Verify guest denial and foreign cart denial of the order endpoint."""

	def setUp(self):
		self.webshop = OrderingWebshop()
		self.webshop.quotations["QTN-CART-2"].coupon_code = "WELCOME"

	def assert_refused(self, user: str) -> None:
		with self.assertRaises(cart.CartAccessDeniedError) as caught:
			self.webshop.order(user, "QTN-CART-2", key=KEY)
		self.assertEqual(caught.exception.http_status_code, 403)
		self.assertEqual((self.webshop.orders, self.webshop.operations), ({}, {}))
		self.assertEqual((self.webshop.stock, self.webshop.coupons), ({"ITEM-1": 10}, {"WELCOME": 0}))
		self.assertNotIn(("place_order", "QTN-CART-2"), self.webshop.calls)

	def test_place_order_guest_denied(self):
		self.assert_refused("Guest")

	def test_place_order_foreign_data_denied(self):
		self.assert_refused(BOB)


if __name__ == "__main__":
	unittest.main()
