# SPDX-License-Identifier: MIT
"""CC-P786: the erpnext_bridge Webshop adapter serves the SDK cart with shipping by region.

- CC-P786-A: the cart lists only the Shipping Rules for the country of its shipping address and
  applies one. Line and shipping prices come from the server (Price List, Pricing Rule, rule amount).
- CC-P786-B: a client price or shipping amount is refused; Webshop is not called.
- CC-P786-C: a cart of another customer, an older cart of the same customer and a Guest are refused.

The test enters through `current_cart()`, the product entry point. The site hook names
`erpnext_bridge.webshop_cart.WebshopCartProvider`. A sample Webshop module stands in for the ready
functions of `webshop.webshop.shopping_cart.cart`; no live service is called.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p786 -v)
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
for app_path in (REPO / "apps" / "platform_core", REPO / "apps" / "erpnext_bridge"):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

from erpnext_bridge.webshop_cart import WebshopCartProvider  # noqa: E402
from platform_core.sdk import cart  # noqa: E402

PROVIDER_PATH = "erpnext_bridge.webshop_cart.WebshopCartProvider"
ALICE = "alice@cc-p786.example.test"
BOB = "bob@cc-p786.example.test"
# Shipping Rule: country of the rule, amount, label.
RULES = {"TR Kargo": ("Turkey", 25, "Standard cargo"), "DE Versand": ("Germany", 40, "Standard post")}


class FakeWebshop:
	"""Sample Webshop: carts are Shopping Cart Quotations, priced like ERPNext on every save."""

	def __init__(self):
		self.user = ALICE
		self.calls = []
		self.parties = {ALICE: "Demo Alice", BOB: "Demo Bob"}
		self.quotations = {
			"QTN-CART-1": self.quotation("Demo Alice", "Turkey"),
			"QTN-CART-2": self.quotation("Demo Alice", "Turkey"),
			"QTN-CART-3": self.quotation("Demo Bob", "Germany"),
		}
		self.session = {ALICE: "QTN-CART-2", BOB: "QTN-CART-3"}

	@staticmethod
	def quotation(party, country):
		return types.SimpleNamespace(party_name=party, country=country, items=[], shipping_rule=None, grand_total=0)

	@staticmethod
	def price(qty):
		# Price List rate 100; a Pricing Rule gives 10 percent off from 2 units.
		return 90 if qty >= 2 else 100

	def save(self, doc):
		for row in doc.items:
			row.rate = self.price(row.qty)
		shipping = RULES[doc.shipping_rule][1] if doc.shipping_rule else 0
		doc.grand_total = sum(row.rate * row.qty for row in doc.items) + shipping

	# Ready functions of webshop.webshop.shopping_cart.cart
	def get_party(self, user=None):
		return types.SimpleNamespace(doctype="Customer", name=self.parties[user or self.user])

	def _get_cart_quotation(self, party=None):
		return types.SimpleNamespace(name=self.session[self.user])

	def update_cart(self, item_code, qty, additional_notes=None, with_items=False):
		self.calls.append(("update_cart", item_code, qty))
		doc = self.quotations[self.session[self.user]]
		doc.items = [row for row in doc.items if row.item_code != item_code]
		doc.items.append(types.SimpleNamespace(item_code=item_code, qty=float(qty), rate=None))
		self.save(doc)

	def get_shipping_rules(self, quotation=None, cart_settings=None):
		return [rule for rule, spec in RULES.items() if spec[0] == quotation.country]

	def apply_shipping_rule(self, shipping_rule):
		self.calls.append(("apply_shipping_rule", shipping_rule))
		doc = self.quotations[self.session[self.user]]
		doc.shipping_rule = shipping_rule
		self.save(doc)

	def site(self, user):
		self.user = user
		module = types.ModuleType("webshop.webshop.shopping_cart.cart")
		for name in ("get_party", "_get_cart_quotation", "update_cart", "get_shipping_rules", "apply_shipping_rule"):
			setattr(module, name, getattr(self, name))
		package = types.ModuleType("webshop.webshop.shopping_cart")
		package.cart = module
		db = types.SimpleNamespace(
			exists=lambda doctype, filters: filters["name"] in self.quotations,
			get_value=lambda doctype, name, field: RULES[name][2],
		)
		frappe = types.SimpleNamespace(
			session=types.SimpleNamespace(user=user),
			get_installed_apps=lambda: ["erpnext", "webshop", "erpnext_bridge"],
			db=db,
			get_doc=lambda doctype, name: self.quotations[name],
			get_hooks=lambda hook: [PROVIDER_PATH] if hook == cart.PROVIDER_HOOK else [],
			get_attr=lambda path: WebshopCartProvider if path == PROVIDER_PATH else None,
		)
		modules = {"frappe": frappe, "webshop": types.ModuleType("webshop"),
			"webshop.webshop": types.ModuleType("webshop.webshop"),
			"webshop.webshop.shopping_cart": package, "webshop.webshop.shopping_cart.cart": module}
		return patch.dict(sys.modules, modules)


class WebshopShippingTest(unittest.TestCase):
	def setUp(self):
		self.webshop = FakeWebshop()

	def call(self, user, method, *args):
		with self.webshop.site(user):
			return getattr(cart.current_cart(), method)(*args)

	def test_shipping_rules_follow_region_and_server_prices(self):
		updated = self.call(ALICE, "update_line", "QTN-CART-2", {"item_code": "ITEM-1", "qty": "2"})
		self.assertEqual(updated.lines, (cart.CartLine("ITEM-1", "2.0", "90"),))
		options = self.call(ALICE, "shipping_options", "QTN-CART-2")
		self.assertEqual(options, (cart.ShippingOption("TR Kargo", "Standard cargo"),))
		with self.assertRaises(cart.ShippingRuleUnavailableError) as caught:
			self.call(ALICE, "apply_shipping", "QTN-CART-2", {"shipping_rule": "DE Versand"})
		self.assertEqual(caught.exception.http_status_code, 422)
		shipped = self.call(ALICE, "apply_shipping", "QTN-CART-2", {"shipping_rule": "TR Kargo"})
		self.assertEqual((shipped.shipping_rule, shipped.grand_total), ("TR Kargo", "205.0"))
		self.assertEqual(self.webshop.calls, [("update_cart", "ITEM-1", "2"), ("apply_shipping_rule", "TR Kargo")])

	def test_client_price_is_refused(self):
		requests = [
			("update_line", {"item_code": "ITEM-1", "qty": "2", "rate": "0.01"}),
			("update_line", {"item_code": "ITEM-1", "qty": "2", "discount_percentage": "100"}),
			("apply_shipping", {"shipping_rule": "TR Kargo", "shipping_amount": "0"}),
		]
		for method, body in requests:
			with self.subTest(body=body), self.assertRaises(cart.ClientPriceRejectedError):
				self.call(ALICE, method, "QTN-CART-2", body)
		self.assertEqual(self.webshop.calls, [])

	def test_cart_of_another_customer_is_refused(self):
		for user, cart_id in ((ALICE, "QTN-CART-3"), (ALICE, "QTN-CART-1"), (ALICE, "QTN-MISSING"), ("Guest", "QTN-CART-2")):
			for method, args in (
				("update_line", ({"item_code": "ITEM-1", "qty": "5"},)),
				("apply_shipping", ({"shipping_rule": "TR Kargo"},)),
			):
				with self.subTest(user=user, cart_id=cart_id, method=method):
					with self.assertRaises(cart.CartAccessDeniedError) as caught:
						self.call(user, method, cart_id, *args)
					self.assertEqual(caught.exception.http_status_code, 403)
		with self.assertRaises(cart.CartAccessDeniedError):
			self.call(ALICE, "shipping_options", "QTN-CART-3")
		self.assertEqual(self.webshop.calls, [])
		self.assertEqual(self.webshop.quotations["QTN-CART-3"].items, [])

	def test_bridge_hook_serves_the_cart_and_answers_503_without_webshop(self):
		from erpnext_bridge import hooks

		self.assertEqual(hooks.cart_provider, PROVIDER_PATH)
		with self.webshop.site(ALICE):
			sys.modules.update(dict.fromkeys([name for name in sys.modules if name.startswith("webshop")]))
			with self.assertRaises(cart.CartBackendUnavailableError) as caught:
				cart.current_cart().shipping_options("QTN-CART-2")
		self.assertEqual(caught.exception.http_status_code, 503)


if __name__ == "__main__":
	unittest.main()
