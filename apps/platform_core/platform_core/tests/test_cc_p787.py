# SPDX-License-Identifier: MIT
"""CC-P787: the open endpoint turns a Webshop cart quotation into one Sales Order per key.

- CC-P787-A: the order total equals the quotation total; the same key returns the same order.
- CC-P787-B: a repeat, a new key for an ordered cart or a foreign key never deducts stock or the
  coupon twice; an order whose total differs from the quotation is rolled back.

The test calls `erpnext_bridge.api.webshop.place_order`, the whitelisted endpoint. The sample
Webshop of CC-P786 stands in for `webshop.webshop.shopping_cart.cart`; no live service is called.

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p787 -v)
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from contextlib import contextmanager
from copy import deepcopy
from unittest.mock import patch

from platform_core.sdk import cart
from platform_core.tests.test_cc_p786 import ALICE, BOB, FakeWebshop

KEY = "00000000-0000-4000-8000-000000000001"
OTHER_KEY = "00000000-0000-4000-8000-000000000002"


class DuplicateEntryError(Exception):
	pass


class OrderingWebshop(FakeWebshop):
	"""Adds Webshop's `place_order`: it submits the cart, opens a Sales Order and deducts once."""

	def __init__(self):
		super().__init__()
		self.stock = {"ITEM-1": 10}
		self.coupons = {"WELCOME": 0}
		self.orders = {}
		self.operations = {}
		self.order_drift = 0
		self.race = None
		self.headers = {}
		self.on_lock = None
		for quotation in self.quotations.values():
			quotation.docstatus = 0
			quotation.order_type = "Shopping Cart"

	def place_order(self):
		name = self.session[self.user]
		doc = self.quotations[name]
		self.calls.append(("place_order", name))
		order = f"SO-{len(self.orders) + 1}"
		self.orders[order] = doc.grand_total + self.order_drift
		for row in doc.items:
			self.stock[row.item_code] -= row.qty
		if getattr(doc, "coupon_code", None):
			self.coupons[doc.coupon_code] += 1
		# Webshop gives the customer a new empty cart after the order.
		self.session[self.user] = f"{name}-NEXT"
		doc.docstatus = 1
		return order

	def get_value(self, doctype, name, fields=None, as_dict=False, for_update=False):
		if doctype == "Quotation":
			if for_update and self.on_lock:
				self.on_lock()
			return self.quotations[name]
		if doctype == "Sales Order":
			return self.orders[name]
		return self.operations.get(name)

	def get_doc(self, doctype, name=None):
		if not isinstance(doctype, dict):
			return self.quotations[name]
		row = dict(doctype)

		def insert(ignore_permissions=False):
			if self.race:
				self.operations[row["operation_key"]] = self.race
			if row["operation_key"] in self.operations:
				raise DuplicateEntryError(row["operation_key"])
			self.operations[row["operation_key"]] = row

		return types.SimpleNamespace(insert=insert)

	def savepoint(self, name):
		self.calls.append(("savepoint", name))
		self.snapshot = deepcopy((self.orders, self.stock, self.coupons, self.session, self.quotations))

	def rollback(self, save_point):
		self.calls.append(("rollback", save_point))
		self.orders, self.stock, self.coupons, self.session, self.quotations = self.snapshot

	@contextmanager
	def site(self, user):
		with super().site(user):
			frappe = sys.modules["frappe"]
			sys.modules["webshop.webshop.shopping_cart.cart"].place_order = self.place_order
			frappe.db.get_value = self.get_value
			frappe.db.savepoint = self.savepoint
			frappe.db.rollback = self.rollback
			frappe.get_doc = self.get_doc
			frappe.DuplicateEntryError = DuplicateEntryError
			frappe.get_request_header = self.headers.get
			frappe.form_dict = {}
			frappe.whitelist = lambda **kwargs: lambda function: function
			yield importlib.import_module("erpnext_bridge.api.webshop")

	def order(self, user, cart_id, key=None, header=None):
		self.headers = {"Idempotency-Key": header} if header else {}
		with self.site(user) as api:
			return api.place_order(cart_id, key)


class WebshopOrderTest(unittest.TestCase):
	def setUp(self):
		self.webshop = OrderingWebshop()
		with self.webshop.site(ALICE):
			service = cart.current_cart()
			service.update_line("QTN-CART-2", {"item_code": "ITEM-1", "qty": "2"})
			service.apply_shipping("QTN-CART-2", {"shipping_rule": "TR Kargo"})
		self.webshop.quotations["QTN-CART-2"].coupon_code = "WELCOME"
		self.webshop.calls.clear()

	def assert_deducted_once(self):
		self.assertEqual((self.webshop.stock, self.webshop.coupons), ({"ITEM-1": 8.0}, {"WELCOME": 1}))
		self.assertEqual(self.webshop.calls.count(("place_order", "QTN-CART-2")), 1)

	def test_order_total_matches_quotation_and_same_key_returns_same_order(self):
		first = self.webshop.order(ALICE, "QTN-CART-2", header=KEY)
		self.assertEqual(first, {"order": "SO-1", "cart_id": "QTN-CART-2", "idempotency_key": KEY,
			"replayed": False, "grand_total": "205.0"})
		again = self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		self.assertEqual(again, first | {"replayed": True})
		self.assertEqual(self.webshop.operations[KEY]["document_name"], "SO-1")
		self.assert_deducted_once()

	def test_retry_and_reuse_never_deduct_twice(self):
		self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		refusals = (
			(ALICE, "QTN-CART-2", OTHER_KEY, cart.CartAccessDeniedError, 403),  # cart already ordered
			(BOB, "QTN-CART-2", KEY, cart.CartAccessDeniedError, 403),  # cart of another customer
			(BOB, "QTN-CART-3", KEY, cart.IdempotencyKeyReusedError, 422),  # key of another cart
			(ALICE, "QTN-CART-2", None, cart.IdempotencyKeyRequiredError, 417),
		)
		for user, cart_id, key, error, status in refusals:
			with self.subTest(user=user, cart_id=cart_id, key=key), self.assertRaises(error) as caught:
				self.webshop.order(user, cart_id, key=key)
			self.assertEqual(caught.exception.http_status_code, status)
		self.assertEqual(self.webshop.quotations["QTN-CART-3"].items, [])
		self.assert_deducted_once()

	def test_order_total_differing_from_quotation_is_rolled_back(self):
		self.webshop.order_drift = 5
		with self.assertRaises(cart.OrderTotalMismatchError) as caught:
			self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		self.assertEqual(caught.exception.http_status_code, 409)
		self.assertEqual(self.webshop.calls[-1], ("rollback", "erb_operation"))
		self.assertEqual(self.webshop.operations, {})
		self.assertEqual((self.webshop.orders, self.webshop.stock, self.webshop.coupons),
			({}, {"ITEM-1": 10}, {"WELCOME": 0}))
		self.assertEqual(self.webshop.session[ALICE], "QTN-CART-2")
		self.assertEqual(self.webshop.quotations["QTN-CART-2"].docstatus, 0)

	def test_failed_webshop_submission_restores_cart_and_stock(self):
		def submit_then_fail():
			self.webshop.place_order()
			raise ValueError("Missing address")

		with self.webshop.site(ALICE) as api:
			module = sys.modules["webshop.webshop.shopping_cart.cart"]
			with patch.object(module, "place_order", submit_then_fail), self.assertRaises(ValueError):
				api.place_order("QTN-CART-2", KEY)
		self.assertEqual(self.webshop.orders, {})
		self.assertEqual(self.webshop.stock, {"ITEM-1": 10})
		self.assertEqual(self.webshop.session[ALICE], "QTN-CART-2")
		self.assertEqual(self.webshop.quotations["QTN-CART-2"].docstatus, 0)

	def test_equal_totals_allow_different_decimal_scales(self):
		with self.webshop.site(ALICE) as api:
			from erpnext_bridge.webshop_cart import WebshopGateway

			with patch.object(WebshopGateway, "order_total", return_value="205.00"):
				self.assertEqual(api.place_order("QTN-CART-2", KEY)["order"], "SO-1")
		self.assert_deducted_once()

	def test_ordered_cart_no_longer_offers_shipping(self):
		self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		with self.webshop.site(ALICE), self.assertRaises(cart.CartAccessDeniedError):
			cart.current_cart().shipping_options("QTN-CART-2")

	def test_parallel_order_committed_while_waiting_for_quotation(self):
		from erpnext_bridge.webshop_cart import ORDER_KIND, request_digest

		def other_request_commits():
			self.webshop.operations[KEY] = {
				"record_kind": ORDER_KIND,
				"request_digest": request_digest(ORDER_KIND, {"cart_id": "QTN-CART-2"}),
				"document_name": self.webshop.place_order(),
			}

		self.webshop.on_lock = other_request_commits
		receipt = self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		self.assertTrue(receipt["replayed"])
		self.assertEqual(receipt["order"], "SO-1")
		self.assert_deducted_once()

	def test_stale_cart_cannot_be_ordered_with_another_key(self):
		self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		self.webshop.session[ALICE] = "QTN-CART-2"
		with self.assertRaises(cart.CartAccessDeniedError):
			self.webshop.order(ALICE, "QTN-CART-2", key=OTHER_KEY)
		self.assert_deducted_once()

	def test_ownership_is_checked_again_after_lock(self):
		doc = self.webshop.quotations["QTN-CART-2"]
		self.webshop.on_lock = lambda: setattr(doc, "party_name", "Demo Bob")
		with self.assertRaises(cart.CartAccessDeniedError):
			self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		self.assertEqual(self.webshop.orders, {})

	def test_unknown_fields_are_rejected_before_ordering(self):
		with self.webshop.site(ALICE) as api:
			for field in ("grand_total", "extra"):
				sys.modules["frappe"].form_dict = {"cmd": api.__name__ + ".place_order", field: 1}
				with self.assertRaises(cart.CartError) as caught:
					api.place_order("QTN-CART-2", KEY)
				self.assertEqual(caught.exception.http_status_code, 417)
		self.assertEqual(self.webshop.orders, {})

	def test_parallel_request_with_same_key_keeps_the_first_order(self):
		self.webshop.race = {"record_kind": "webshop_order", "request_digest": None, "document_name": "SO-9"}
		from erpnext_bridge.webshop_cart import ORDER_KIND, request_digest

		self.webshop.race["request_digest"] = request_digest(ORDER_KIND, {"cart_id": "QTN-CART-2"})
		self.webshop.orders["SO-9"] = 205.0
		receipt = self.webshop.order(ALICE, "QTN-CART-2", key=KEY)
		self.assertEqual((receipt["order"], receipt["replayed"]), ("SO-9", True))
		self.assertEqual(self.webshop.calls[-1], ("rollback", "erb_operation"))


if __name__ == "__main__":
	unittest.main()
