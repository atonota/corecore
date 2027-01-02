# SPDX-License-Identifier: MIT
"""Webshop v16 provider of the SDK cart contract (CC-P703, CC-P786).

The contract is `platform_core.sdk.cart`. Webshop keeps the cart as a "Shopping Cart" Quotation.
This adapter calls only the ready functions of `webshop.webshop.shopping_cart.cart` and the Frappe
document API. It copies no Webshop code and writes no table itself.

- Prices: Webshop saves the Quotation, so ERPNext applies the Price List and Pricing Rules on the
  server. The adapter never sends a rate.
- Shipping: `get_shipping_rules` lists the Shipping Rules for the country of the cart's shipping
  address; `apply_shipping_rule` applies one and ERPNext computes the amount.
- Webshop changes only the session user's open cart, so any other cart id is refused.
- Orders use the bridge's unique operation key and the same transaction as the Sales Order.
  Only the original cart can replay a key, even after Webshop has submitted the quotation.
- Without Webshop on the site the cart answers `CartBackendUnavailableError`.
"""

from __future__ import annotations

from decimal import Decimal

from platform_core.sdk.business_documents import DraftRequest, request_digest
from platform_core.sdk.cart import (
	Cart,
	CartAccessDeniedError,
	CartBackendUnavailableError,
	CartLine,
	IdempotencyKeyReusedError,
	OrderReceipt,
	ShippingOption,
)

from erpnext_bridge.gateway import OPERATION_DOCTYPE, SAVEPOINT, _store_operation

CART_ORDER_TYPE = "Shopping Cart"
ORDER_KIND = "webshop_order"


def _text_number(number: object) -> str:
	return str(Decimal(str(number or 0)))


class WebshopGateway:
	"""The only place that imports Webshop."""

	@staticmethod
	def _cart():
		import frappe

		if "webshop" not in frappe.get_installed_apps():
			raise CartBackendUnavailableError("Webshop is not installed on this site.")
		try:
			from webshop.webshop.shopping_cart import cart
		except ImportError as error:
			raise CartBackendUnavailableError("Webshop is not installed on this site.") from error
		return cart

	def party(self, user: str) -> str | None:
		import frappe

		cart = self._cart()
		try:
			party = cart.get_party(user)
		except frappe.Redirect:
			# Webshop redirects new contacts when the cart is turned off.
			return None
		return party.name if party is not None and party.doctype == "Customer" else None

	def session_cart(self) -> str | None:
		# The Quotation that Webshop's update_cart and apply_shipping_rule will change.
		return self._cart()._get_cart_quotation().name

	def quotation(self, name: str):
		import frappe

		# A submitted quotation remains readable only to identify a repeated order.
		filters = {
			"name": name,
			"order_type": CART_ORDER_TYPE,
			"quotation_to": "Customer",
			"docstatus": ["in", [0, 1]],
		}
		return frappe.get_doc("Quotation", name) if frappe.db.exists("Quotation", filters) else None

	def update_cart(self, item_code: str, qty: str) -> None:
		# Webshop 514190b otherwise reads quotation.name after deleting the final line.
		if Decimal(qty) == 0:
			self._cart().update_cart(item_code, qty, with_items=True)
		else:
			self._cart().update_cart(item_code, qty)

	def shipping_rules(self, quotation) -> list[tuple[str, str]]:
		import frappe

		rules = self._cart().get_shipping_rules(quotation) or []
		return [(rule, frappe.db.get_value("Shipping Rule", rule, "label") or rule) for rule in rules]

	def apply_shipping_rule(self, rule: str) -> None:
		self._cart().apply_shipping_rule(rule)

	def _earlier_order(self, request: DraftRequest) -> str | None:
		import frappe

		fields = ["record_kind", "request_digest", "document_type", "document_name"]
		row = frappe.db.get_value(OPERATION_DOCTYPE, request.operation_key, fields, as_dict=True, for_update=True)
		if not row:
			return None
		if (
			row["record_kind"] != ORDER_KIND
			or row["request_digest"] != request.digest
			or row["document_type"] != "Sales Order"
		):
			raise IdempotencyKeyReusedError("The idempotency key was used for another request.")
		return row["document_name"]

	def place_order(self, cart_id: str, key: str) -> OrderReceipt:
		"""Serialize checkout on the quotation and replay the key only for that cart."""
		import frappe

		values = {"cart_id": cart_id}
		request = DraftRequest(ORDER_KIND, key, values, "erpnext_bridge", request_digest(ORDER_KIND, values))
		status = frappe.db.get_value("Quotation", cart_id, "docstatus", for_update=True)
		if status not in (0, 1):
			raise CartAccessDeniedError("The cart does not belong to the session customer.")
		earlier = self._earlier_order(request)
		if earlier is not None:
			return OrderReceipt(earlier, cart_id, key, replayed=True)
		if status != 0 or self.session_cart() != cart_id:
			raise CartAccessDeniedError("Only the session customer's open cart can be ordered.")

		frappe.db.savepoint(SAVEPOINT)
		order = self._cart().place_order()
		try:
			_store_operation(frappe, request, "Sales Order", order)
		except frappe.DuplicateEntryError:
			frappe.db.rollback(save_point=SAVEPOINT)
			earlier = self._earlier_order(request)
			if earlier is None:
				raise
			return OrderReceipt(earlier, cart_id, key, replayed=True)
		return OrderReceipt(order, cart_id, key)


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
		current = self.get_cart(cart_id) if Decimal(qty) == 0 else None
		self._webshop.update_cart(item_code, qty)
		updated = self.get_cart(cart_id)
		if updated is not None:
			return updated
		if current is not None:
			return Cart(cart_id, current.customer, ())
		raise CartAccessDeniedError("The cart does not belong to the session customer.")

	def shipping_options(self, cart_id: str) -> tuple[ShippingOption, ...]:
		self._session_cart(cart_id)
		rules = self._webshop.shipping_rules(self._webshop.quotation(cart_id))
		return tuple(ShippingOption(rule, label) for rule, label in rules)

	def apply_shipping(self, cart_id: str, rule: str) -> Cart:
		self._session_cart(cart_id)
		self._webshop.apply_shipping_rule(rule)
		return self.get_cart(cart_id)

	def place_order(self, cart_id: str, idempotency_key: str) -> OrderReceipt:
		"""Convert the owned quotation once using Webshop's native checkout."""
		return self._webshop.place_order(cart_id, idempotency_key)
