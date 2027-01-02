# SPDX-License-Identifier: MIT
"""Webshop provider of the SDK cart contract (CC-P703).

The contract is `platform_core.sdk.cart`. The Webshop app keeps the cart: a draft Quotation with
the order type "Shopping Cart". This adapter calls only Webshop's own cart functions in
`webshop.webshop.shopping_cart.cart` and reads the Quotation through the Frappe document API.
It copies no Webshop code and adds no table.

- Webshop prices every line on the server from its price list. The contract passes only the item
  code and the quantity, so a client price never reaches Webshop.
- Webshop edits the open cart of the session user. A call for any other cart id is refused before
  Webshop runs, so the adapter never changes a cart that the caller did not name.
- Webshop orders have no idempotency key. The adapter stores the key as an "Info" comment on the
  Sales Order that Webshop opens. A repeated key returns that order.
- Webshop is not a required app. On a site without it every call gives `backend_not_installed`.
"""

from __future__ import annotations

import importlib
from decimal import Decimal

from platform_core.sdk.cart import (
	Cart,
	CartAccessDeniedError,
	CartBackendUnavailableError,
	CartLine,
	OrderReceipt,
)

WEBSHOP_APP = "webshop"
WEBSHOP_CART = "webshop.webshop.shopping_cart.cart"
CART_ORDER_TYPE = "Shopping Cart"
ORDER_KEY_PREFIX = "corecore-cart-order-key:"


def _number(amount) -> str:
	return format(Decimal(str(amount or 0)).normalize(), "f")


def _cart(quotation) -> Cart:
	lines = tuple(
		CartLine(row.item_code, _number(row.qty), _number(row.rate)) for row in quotation.get("items") or []
	)
	return Cart(quotation.name, quotation.party_name, lines)


class WebshopCartProvider:
	"""Runs the cart calls of the SDK contract through the Webshop app."""

	def _webshop(self):
		import frappe

		if WEBSHOP_APP not in frappe.get_installed_apps():
			raise CartBackendUnavailableError("The Webshop app is not installed on this site.")
		return importlib.import_module(WEBSHOP_CART)

	def customer_for_user(self, user: str) -> str | None:
		import frappe

		webshop = self._webshop()
		try:
			party = webshop.get_party(user)
		except frappe.Redirect:
			# Webshop redirects a new user to /contact when its cart is turned off.
			return None
		return party.name if party is not None and party.doctype == "Customer" else None

	def get_cart(self, cart_id: str) -> Cart | None:
		import frappe

		self._webshop()
		if not frappe.db.exists("Quotation", cart_id):
			return None
		quotation = frappe.get_doc("Quotation", cart_id)
		if (
			quotation.order_type != CART_ORDER_TYPE
			or quotation.quotation_to != "Customer"
			or quotation.docstatus not in (0, 1)
		):
			return None
		return _cart(quotation)

	def _open_cart(self, webshop, cart_id: str):
		quotation = webshop._get_cart_quotation()
		if quotation.name != cart_id:
			raise CartAccessDeniedError("Only the open cart of the session user can change.")
		return quotation

	def update_line(self, cart_id: str, item_code: str, qty: str) -> Cart:
		webshop = self._webshop()
		customer = self._open_cart(webshop, cart_id).party_name
		webshop.update_cart(item_code, qty)
		# Webshop deletes the Quotation when the last line goes to zero.
		return self.get_cart(cart_id) or Cart(cart_id, customer, ())

	def place_order(self, cart_id: str, idempotency_key: str) -> OrderReceipt:
		import frappe

		webshop = self._webshop()
		marker = ORDER_KEY_PREFIX + idempotency_key
		earlier = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Sales Order", "comment_type": "Info", "content": marker},
			pluck="reference_name",
			limit=1,
		)
		if earlier:
			ordered_cart = frappe.db.get_value("Sales Order Item", {"parent": earlier[0]}, "prevdoc_docname")
			return OrderReceipt(earlier[0], ordered_cart, idempotency_key, replayed=True)
		self._open_cart(webshop, cart_id)
		order = webshop.place_order()
		frappe.get_doc("Sales Order", order).add_comment("Info", marker)
		return OrderReceipt(order, cart_id, idempotency_key)
