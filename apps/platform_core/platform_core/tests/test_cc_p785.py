# SPDX-License-Identifier: MIT
"""CC-P785: the SDK cart contract keeps prices, ownership and orders on the server.

- CC-P785-A: a cart line that carries a client price is refused. The provider is not called.
- CC-P785-B: a cart of another customer, or a missing cart, is refused for the session user.
- CC-P785-C: an order needs an idempotency key. The same key returns the first order; the same
  key for another cart is refused.

The test enters through `current_cart()`, the product entry point. It reads the site's hooks and
session like on a Frappe site. A sample provider stands in for the webshop.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p785 -v)
"""

from __future__ import annotations

import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

CORE_APP = Path(__file__).resolve().parents[2]
if str(CORE_APP) not in sys.path:
	sys.path.insert(0, str(CORE_APP))

from platform_core.sdk import cart  # noqa: E402
from platform_core.sdk.fake_providers import FakeCart  # noqa: E402

PROVIDER_PATH = "platform_core.sdk.fake_providers.FakeCart"
ALICE = "alice@cc-p785.example.test"
BOB = "bob@cc-p785.example.test"


def site(user: str, hooks: list[str]):
	# A stand-in Frappe site: its session and the provider hook of its installed apps.
	frappe = types.SimpleNamespace(
		session=types.SimpleNamespace(user=user),
		get_hooks=lambda name: hooks if name == cart.PROVIDER_HOOK else [],
		get_attr=lambda path: FakeCart if path == PROVIDER_PATH else None,
	)
	return patch.dict(sys.modules, {"frappe": frappe})


class CartContractTest(unittest.TestCase):
	def setUp(self):
		FakeCart.reset()
		FakeCart.customers.update({ALICE: "Demo Alice", BOB: "Demo Bob"})
		FakeCart.carts.update({
			"cart-alice": {"customer": "Demo Alice", "lines": {"ITEM-1": "1"}},
			"cart-bob": {"customer": "Demo Bob", "lines": {"ITEM-1": "2"}},
		})

	def service(self, user=ALICE):
		with site(user, [PROVIDER_PATH]):
			return cart.current_cart()

	def test_client_price_is_refused(self):
		service = self.service()
		for field in ("rate", "price_list_rate", "amount", "discount_percentage"):
			with self.subTest(field=field), self.assertRaises(cart.ClientPriceRejectedError) as caught:
				service.update_line("cart-alice", {"item_code": "ITEM-1", "qty": "3", field: "0.01"})
			self.assertEqual(caught.exception.reason, "client_price_rejected")
		self.assertEqual(FakeCart.calls, [])
		updated = service.update_line("cart-alice", {"item_code": "ITEM-1", "qty": "3"})
		self.assertEqual(updated.lines[0].qty, "3")
		self.assertEqual(updated.lines[0].rate, FakeCart.PRICE)

	def test_cart_of_another_customer_is_refused(self):
		service = self.service()
		for cart_id in ("cart-bob", "cart-missing"):
			with self.subTest(cart_id=cart_id):
				with self.assertRaises(cart.CartAccessDeniedError) as caught:
					service.update_line(cart_id, {"item_code": "ITEM-1", "qty": "9"})
				self.assertEqual(caught.exception.http_status_code, 403)
				with self.assertRaises(cart.CartAccessDeniedError):
					service.place_order(cart_id, str(uuid.uuid4()))
		self.assertEqual(FakeCart.carts["cart-bob"]["lines"], {"ITEM-1": "2"})
		self.assertEqual(FakeCart.orders, {})
		with self.assertRaises(cart.CartAccessDeniedError):
			self.service("Guest").update_line("cart-alice", {"item_code": "ITEM-1", "qty": "1"})

	def test_order_needs_idempotency_key_and_opens_once(self):
		service = self.service()
		for key in (None, "", "not-a-key", str(uuid.uuid4()).upper()):
			with self.subTest(key=key), self.assertRaises(cart.IdempotencyKeyRequiredError):
				service.place_order("cart-alice", key)
		self.assertEqual(FakeCart.orders, {})
		key = str(uuid.uuid4())
		first = service.place_order("cart-alice", key)
		again = service.place_order("cart-alice", key)
		self.assertFalse(first.replayed)
		self.assertTrue(again.replayed)
		self.assertEqual(first.order, again.order)
		self.assertEqual(len(FakeCart.orders), 1)
		FakeCart.carts["cart-alice-2"] = {"customer": "Demo Alice", "lines": {"ITEM-1": "1"}}
		with self.assertRaises(cart.IdempotencyKeyReusedError):
			service.place_order("cart-alice-2", key)
		self.assertEqual(len(FakeCart.orders), 1)

	def test_site_without_provider_is_refused(self):
		with site(ALICE, []), self.assertRaises(cart.CartBackendUnavailableError) as caught:
			cart.current_cart().place_order("cart-alice", str(uuid.uuid4()))
		self.assertEqual(caught.exception.http_status_code, 503)


if __name__ == "__main__":
	unittest.main()
