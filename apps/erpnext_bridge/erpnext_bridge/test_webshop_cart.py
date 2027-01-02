# SPDX-License-Identifier: MIT
"""CC-P703: cart calls of the SDK contract run through the Webshop app.

- CC-P703-A: a quantity change of one variant is priced again by Webshop. The cart the SDK returns
  matches the Webshop cart. A client price never reaches Webshop.
- CC-P703-B: the cart of another customer cannot be read or changed. A second tenant without
  Webshop gets `backend_not_installed`.

The tests enter through `platform_core.sdk.cart.current_cart()` and read the provider hook from
this app's `hooks.py`. A stand-in Frappe site and a stand-in Webshop cart module keep the cart;
the stand-in follows `webshop/webshop/shopping_cart/cart.py` at commit 514190b.

Run from the repository root:

PYTHONPATH=apps/platform_core:apps/erpnext_bridge python3.14 -B -m unittest erpnext_bridge.test_webshop_cart -v
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

APPS = Path(__file__).resolve().parents[2]
for app in ("platform_core", "erpnext_bridge"):
	if str(APPS / app) not in sys.path:
		sys.path.insert(0, str(APPS / app))

from platform_core.sdk import cart

from erpnext_bridge import hooks

ALICE, BOB = "alice@cc-p703.example.test", "bob@cc-p703.example.test"
VARIANT = "TSHIRT-RED-M"


class Row(dict):
	__getattr__ = dict.get


class Doc(Row):
	@property
	def items(self):
		return self["items"]


class DuplicateEntryError(Exception):
	pass


class Site:
	"""One stand-in tenant: its Frappe API, its session user and, if installed, Webshop."""

	def __init__(self, user: str, webshop: bool = True):
		self.user, self.calls, self.operations, self.orders = user, [], {}, {}
		self.race = None
		self.rollbacks = []
		self.customers = {ALICE: "Demo Alice", BOB: "Demo Bob"}
		self.prices = {VARIANT: 12.5}
		self.quotations = {
			"QTN-CART-1": Doc(
				name="QTN-CART-1",
				party_name="Demo Alice",
				contact_email=ALICE,
				docstatus=0,
				quotation_to="Customer",
				order_type="Shopping Cart",
				items=[Row(item_code=VARIANT, qty=1.0, rate=12.5)],
			),
			"QTN-CART-2": Doc(
				name="QTN-CART-2",
				party_name="Demo Bob",
				contact_email=BOB,
				docstatus=0,
				quotation_to="Customer",
				order_type="Shopping Cart",
				items=[Row(item_code=VARIANT, qty=2.0, rate=12.5)],
			),
		}
		self.apps = ["frappe", "erpnext", "platform_core", "erpnext_bridge"] + (
			["webshop"] if webshop else []
		)

	def quotation_exists(self, doctype, filters):
		doc = self.quotations.get(filters["name"])
		if doctype != "Quotation" or not doc:
			return False
		for field, expected in filters.items():
			if field == "docstatus" and isinstance(expected, list):
				if expected[0] != "in" or doc.docstatus not in expected[1]:
					return False
			elif doc[field] != expected:
				return False
		return True

	def get_value(self, doctype, name, fields, **options):
		if not options.get("for_update"):
			raise AssertionError("The order must lock the cart and its operation key.")
		if doctype == "Quotation":
			return self.quotations[name].docstatus
		if doctype != "ERB Operation":
			raise AssertionError(doctype)
		return self.operations.get(name)

	def savepoint(self, name):
		self.before = (name, dict(self.orders))

	def rollback(self, save_point):
		if save_point != self.before[0]:
			raise AssertionError(save_point)
		self.rollbacks.append(save_point)
		self.orders = self.before[1]

	def frappe(self):
		db = types.SimpleNamespace(
			exists=self.quotation_exists,
			get_value=self.get_value,
			savepoint=self.savepoint,
			rollback=self.rollback,
		)
		return types.SimpleNamespace(
			session=types.SimpleNamespace(user=self.user),
			get_hooks=lambda name: [getattr(hooks, name)] if hasattr(hooks, name) else [],
			get_attr=lambda path: getattr(
				importlib.import_module(path.rsplit(".", 1)[0]), path.rsplit(".", 1)[1]
			),
			get_installed_apps=lambda: list(self.apps),
			Redirect=type("Redirect", (Exception,), {}),
			DuplicateEntryError=DuplicateEntryError,
			db=db,
			get_doc=self.get_doc,
		)

	def get_doc(self, doctype, name=None):
		if doctype == "Quotation":
			return self.quotations[name]
		if doctype["doctype"] != "ERB Operation":
			raise AssertionError(doctype)
		row = dict(doctype)

		def insert(**kwargs):
			key = row["operation_key"]
			if self.race:
				self.operations[key] = row | {"document_name": self.race}
			if key in self.operations:
				raise DuplicateEntryError(key)
			self.operations[key] = row

		return types.SimpleNamespace(insert=insert)

	def webshop(self):
		# Webshop's cart functions work on the open cart of the session user.
		def open_cart():
			return next(
				q for q in self.quotations.values() if q.contact_email == self.user and q.docstatus == 0
			)

		def update_cart(item_code, qty, *, with_items=False):
			self.calls.append(("update_cart", item_code, qty))
			quotation = open_cart()
			if float(qty) == 0:
				if not with_items:
					raise AssertionError("Webshop would read the deleted quotation's name.")
				del self.quotations[quotation.name]
				return {}
			rows = [row for row in quotation["items"] if row.item_code == item_code]
			if not rows:
				quotation["items"].append(Row(item_code=item_code))
			row = rows[0] if rows else quotation["items"][-1]
			row.update(qty=float(qty), rate=self.prices[item_code])
			quotation.grand_total = row.qty * row.rate
			return {"name": quotation.name}

		def place_order():
			self.calls.append(("place_order",))
			quotation = open_cart()
			quotation["docstatus"] = 1
			order = f"SAL-ORD-{len(self.orders) + 1}"
			self.orders[order] = quotation.name
			return order

		return types.SimpleNamespace(
			get_party=lambda user: types.SimpleNamespace(doctype="Customer", name=self.customers[user]),
			_get_cart_quotation=open_cart,
			update_cart=update_cart,
			place_order=place_order,
		)

	def service(self):
		module = self.webshop()
		modules = {
			"frappe": self.frappe(),
			"webshop.webshop.shopping_cart": types.SimpleNamespace(cart=module),
			"webshop.webshop.shopping_cart.cart": module,
		}
		self.patcher = patch.dict(sys.modules, modules)
		self.patcher.start()
		return cart.current_cart()


class WebshopCartTest(unittest.TestCase):
	def site(self, user=ALICE, webshop=True):
		site = Site(user, webshop)
		service = site.service()
		self.addCleanup(site.patcher.stop)
		return site, service

	def test_quantity_change_is_priced_by_webshop(self):
		site, service = self.site()
		with self.assertRaises(cart.ClientPriceRejectedError):
			service.update_line("QTN-CART-1", {"item_code": VARIANT, "qty": "3", "rate": "0.01"})
		self.assertEqual(site.calls, [])
		site.prices[VARIANT] = 11.0
		updated = service.update_line("QTN-CART-1", {"item_code": VARIANT, "qty": "3"})
		self.assertEqual(site.calls, [("update_cart", VARIANT, "3")])
		self.assertEqual(
			updated,
			cart.Cart(
				"QTN-CART-1", "Demo Alice", (cart.CartLine(VARIANT, "3.0", "11.0"),), grand_total="33.0"
			),
		)
		self.assertEqual(
			updated.lines,
			tuple(
				cart.CartLine(row.item_code, str(row.qty), str(row.rate))
				for row in site.quotations["QTN-CART-1"]["items"]
			),
		)

	def test_cart_of_another_customer_is_refused(self):
		site, service = self.site()
		for call in (
			lambda: service.update_line("QTN-CART-2", {"item_code": VARIANT, "qty": "9"}),
			lambda: service.place_order("QTN-CART-2", str(uuid.uuid4())),
			lambda: service.update_line("QTN-MISSING", {"item_code": VARIANT, "qty": "9"}),
		):
			with self.assertRaises(cart.CartAccessDeniedError) as caught:
				call()
			self.assertEqual(caught.exception.http_status_code, 403)
		self.assertEqual((site.calls, site.quotations["QTN-CART-2"]["items"][0].qty), ([], 2.0))
		other_tenant = self.site(user=BOB, webshop=False)[1]
		with self.assertRaises(cart.CartBackendUnavailableError) as caught:
			other_tenant.update_line("QTN-CART-2", {"item_code": VARIANT, "qty": "9"})
		self.assertEqual(caught.exception.reason, "backend_not_installed")

	def test_order_key_returns_the_first_order(self):
		site, service = self.site()
		key = str(uuid.uuid4())
		first = service.place_order("QTN-CART-1", key)
		again = service.place_order("QTN-CART-1", key)
		self.assertEqual((first.order, again.order, again.replayed), ("SAL-ORD-1", "SAL-ORD-1", True))
		self.assertEqual(site.calls, [("place_order",)])

	def test_unrelated_or_cancelled_quotation_is_not_a_cart(self):
		site, service = self.site()
		doc = site.quotations["QTN-CART-1"]
		for field, invalid_value in (("order_type", "Sales"), ("quotation_to", "Lead"), ("docstatus", 2)):
			with self.subTest(field=field), patch.dict(doc, {field: invalid_value}):
				with self.assertRaises(cart.CartAccessDeniedError):
					service.update_line("QTN-CART-1", {"item_code": VARIANT, "qty": "1"})
		self.assertEqual(site.calls, [])

	def test_deleting_last_line_returns_an_empty_cart(self):
		site, service = self.site()
		empty_cart = service.update_line("QTN-CART-1", {"item_code": VARIANT, "qty": "0"})
		self.assertEqual(empty_cart, cart.Cart("QTN-CART-1", "Demo Alice", ()))
		self.assertNotIn("QTN-CART-1", site.quotations)

	def test_new_key_after_checkout_and_key_reuse_on_a_second_cart_are_refused(self):
		site, service = self.site()
		key = str(uuid.uuid4())
		service.place_order("QTN-CART-1", key)
		with self.assertRaises(cart.CartAccessDeniedError):
			service.place_order("QTN-CART-1", str(uuid.uuid4()))
		site.quotations["QTN-NEXT"] = Doc(site.quotations["QTN-CART-1"], name="QTN-NEXT", docstatus=0)
		with self.assertRaises(cart.IdempotencyKeyReusedError):
			service.place_order("QTN-NEXT", key)
		self.assertEqual(site.calls, [("place_order",)])

	def test_duplicate_key_rolls_back_the_later_order(self):
		site, service = self.site()
		site.race = "SAL-ORD-EARLIER"
		receipt = service.place_order("QTN-CART-1", str(uuid.uuid4()))
		self.assertEqual((receipt.order, receipt.replayed), ("SAL-ORD-EARLIER", True))
		self.assertEqual(site.rollbacks, ["erb_operation"])
		self.assertEqual(site.orders, {})


if __name__ == "__main__":
	unittest.main()
