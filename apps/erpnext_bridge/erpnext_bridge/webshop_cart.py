# SPDX-License-Identifier: MIT
"""Webshop v16 provider of the SDK cart contract (CC-P786).

The contract is `platform_core.sdk.cart`. Webshop keeps the cart as a "Shopping Cart" Quotation.
This adapter calls only the ready functions of `webshop.webshop.shopping_cart.cart` and the Frappe
document API. It copies no Webshop code and writes no table itself.

- Prices: Webshop saves the Quotation, so ERPNext applies the Price List and Pricing Rules on the
  server. The adapter never sends a rate.
- Shipping: `get_shipping_rules` lists the Shipping Rules for the country of the cart's shipping
  address; `apply_shipping_rule` applies one and ERPNext computes the amount.
- Webshop changes only the session user's open cart, so any other cart id is refused.
- Without Webshop on the site the cart answers `CartBackendUnavailableError`.
"""

from __future__ import annotations

from decimal import Decimal

from platform_core.sdk.cart import (
	Cart,
	CartAccessDeniedError,
	CartBackendUnavailableError,
	CartLine,
	ShippingOption,
)

CART_ORDER_TYPE = "Shopping Cart"


def _text_number(number: object) -> str:
	return str(Decimal(str(number or 0)))


class WebshopGateway:
	"""The only place that imports Webshop."""

	@staticmethod
	def _cart():
		try:
			from webshop.webshop.shopping_cart import cart
		except ImportError as error:
			raise CartBackendUnavailableError("Webshop is not installed on this site.") from error
		return cart

	def party(self, user: str) -> str | None:
		party = self._cart().get_party(user)
		return party.name if party is not None and party.doctype == "Customer" else None

	def session_cart(self) -> str | None:
		# The Quotation that Webshop's update_cart and apply_shipping_rule will change.
		return self._cart()._get_cart_quotation().name

	def quotation(self, name: str):
		import frappe

		filters = {"name": name, "order_type": CART_ORDER_TYPE, "docstatus": 0}
		return frappe.get_doc("Quotation", name) if frappe.db.exists("Quotation", filters) else None

	def update_cart(self, item_code: str, qty: str) -> None:
		self._cart().update_cart(item_code, qty)

	def shipping_rules(self, quotation) -> list[tuple[str, str]]:
		import frappe

		rules = self._cart().get_shipping_rules(quotation) or []
		return [(rule, frappe.db.get_value("Shipping Rule", rule, "label") or rule) for rule in rules]

	def apply_shipping_rule(self, rule: str) -> None:
		self._cart().apply_shipping_rule(rule)


class WebshopCartProvider:
	"""The `cart_provider` of a site with Webshop. The SDK checks ownership before each call."""

	def __init__(self, webshop: WebshopGateway | None = None):
		self._webshop = webshop or WebshopGateway()

	def customer_for_user(self, user: str) -> str | None:
		return self._webshop.party(user)

	def get_cart(self, cart_id: str) -> Cart | None:
		doc = self._webshop.quotation(cart_id)
		if doc is None:
			return None
		lines = tuple(
			CartLine(row.item_code, _text_number(row.qty), _text_number(row.rate)) for row in doc.items
		)
		return Cart(cart_id, doc.party_name, lines, doc.shipping_rule or "", _text_number(doc.grand_total))

	def _session_cart(self, cart_id: str):
		if self._webshop.session_cart() != cart_id:
			raise CartAccessDeniedError("The cart does not belong to the session customer.")

	def update_line(self, cart_id: str, item_code: str, qty: str) -> Cart:
		self._session_cart(cart_id)
		self._webshop.update_cart(item_code, qty)
		return self.get_cart(cart_id)

	def shipping_options(self, cart_id: str) -> tuple[ShippingOption, ...]:
		rules = self._webshop.shipping_rules(self._webshop.quotation(cart_id))
		return tuple(ShippingOption(rule, label) for rule, label in rules)

	def apply_shipping(self, cart_id: str, rule: str) -> Cart:
		self._session_cart(cart_id)
		self._webshop.apply_shipping_rule(rule)
		return self.get_cart(cart_id)

	def place_order(self, cart_id: str, idempotency_key: str):
		# Orders from the Webshop cart are not served by this adapter yet; the site keeps its answer.
		raise CartBackendUnavailableError("This webshop adapter does not place orders yet.")
