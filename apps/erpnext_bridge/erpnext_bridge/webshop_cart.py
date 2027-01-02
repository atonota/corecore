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
- Order (CC-P787): Webshop's `place_order` submits the cart Quotation and the Sales Order, so
  ERPNext deducts stock and the coupon once. One `ERB Operation` row per idempotency key is saved
  with the order behind a savepoint; a repeated key returns that order and never calls Webshop.
  An order whose total differs from the quotation is rolled back.
- Without Webshop on the site the cart answers `CartBackendUnavailableError`.
"""

from __future__ import annotations

from decimal import Decimal

from platform_core.sdk.cart import (
	Cart,
	CartAccessDeniedError,
	CartBackendUnavailableError,
	CartLine,
	IdempotencyKeyReusedError,
	OrderReceipt,
	OrderTotalMismatchError,
	ShippingOption,
)
from platform_core.sdk.business_documents import request_digest

from erpnext_bridge.gateway import OPERATION_DOCTYPE, SAVEPOINT

CART_ORDER_TYPE = "Shopping Cart"
ORDER_KIND = "webshop_order"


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

		# An ordered (submitted) cart stays readable so that a repeated order call finds it.
		filters = {"name": name, "order_type": CART_ORDER_TYPE, "docstatus": ["<", 2]}
		return frappe.get_doc("Quotation", name) if frappe.db.exists("Quotation", filters) else None

	def update_cart(self, item_code: str, qty: str) -> None:
		self._cart().update_cart(item_code, qty)

	def shipping_rules(self, quotation) -> list[tuple[str, str]]:
		import frappe

		rules = self._cart().get_shipping_rules(quotation) or []
		return [(rule, frappe.db.get_value("Shipping Rule", rule, "label") or rule) for rule in rules]

	def apply_shipping_rule(self, rule: str) -> None:
		self._cart().apply_shipping_rule(rule)

	def order_total(self, order: str) -> str:
		import frappe

		return _text_number(frappe.db.get_value("Sales Order", order, "grand_total", for_update=True))

	def lock_quotation(self, name: str):
		"""Serialize orders before loading the operation key, including the first use of a key."""
		import frappe

		doc = frappe.db.get_value(
			"Quotation", name, ["party_name", "order_type", "docstatus", "grand_total"],
			as_dict=True, for_update=True,
		)
		if (not doc or doc.order_type != CART_ORDER_TYPE or doc.docstatus not in (0, 1)
				or not doc.party_name or doc.party_name != self.party(frappe.session.user)):
			raise CartAccessDeniedError("The cart does not belong to the session customer.")
		return doc

	def earlier_order(self, key: str) -> dict | None:
		import frappe

		fields = ["record_kind", "request_digest", "document_name"]
		return frappe.db.get_value(OPERATION_DOCTYPE, key, fields, as_dict=True, for_update=True) or None

	def place_order(self, key: str, digest: str, quoted_total: str) -> str | None:
		"""Place the session cart's order once; None when a parallel call stored the key first."""
		import frappe

		frappe.db.savepoint(SAVEPOINT)
		try:
			order = self._cart().place_order()
			if Decimal(self.order_total(order)) != Decimal(quoted_total):
				raise OrderTotalMismatchError("The order total differs from the cart quotation. No order was kept.")
			row = {
				"doctype": OPERATION_DOCTYPE,
				"operation_key": key,
				"record_kind": ORDER_KIND,
				"module": "erpnext_bridge",
				"request_digest": digest,
				"document_type": "Sales Order",
				"document_name": order,
			}
			# ignore-permissions: internal key row; Webshop checked the session customer's cart.
			frappe.get_doc(row).insert(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions
		except Exception as failure:
			frappe.db.rollback(save_point=SAVEPOINT)
			if isinstance(failure, frappe.DuplicateEntryError) and self.earlier_order(key):
				return None
			raise
		return order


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
		self._session_cart(cart_id)
		rules = self._webshop.shipping_rules(self._webshop.quotation(cart_id))
		return tuple(ShippingOption(rule, label) for rule, label in rules)

	def apply_shipping(self, cart_id: str, rule: str) -> Cart:
		self._session_cart(cart_id)
		self._webshop.apply_shipping_rule(rule)
		return self.get_cart(cart_id)

	def place_order(self, cart_id: str, idempotency_key: str) -> OrderReceipt:
		digest = request_digest(ORDER_KIND, {"cart_id": cart_id})
		quotation = self._webshop.lock_quotation(cart_id)
		earlier = self._webshop.earlier_order(idempotency_key)
		if earlier is None:
			if quotation.docstatus != 0:
				raise CartAccessDeniedError("The cart has already been ordered.")
			self._session_cart(cart_id)
			order = self._webshop.place_order(idempotency_key, digest, _text_number(quotation.grand_total))
			if order is not None:
				return OrderReceipt(order, cart_id, idempotency_key, False, self._webshop.order_total(order))
			earlier = self._webshop.earlier_order(idempotency_key)
		if earlier["record_kind"] != ORDER_KIND or earlier["request_digest"] != digest:
			raise IdempotencyKeyReusedError("The idempotency key was used for another request.")
		order = earlier["document_name"]
		return OrderReceipt(order, cart_id, idempotency_key, True, self._webshop.order_total(order))
