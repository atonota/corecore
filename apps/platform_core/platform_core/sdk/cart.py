# SPDX-License-Identifier: MIT
"""Open cart contract of a webshop (CC-P785).

The webshop keeps the cart, its prices and its orders. The core knows only this contract. An app
names its provider class in its own `hooks.py`:

	cart_provider = "webshop_bridge.cart.WebshopCartProvider"

- A cart line carries an item code and a quantity. Any price field from the client is refused.
  The provider prices every line on the server.
- Every call checks that the cart belongs to the customer of the session user. A missing cart
  and a cart of another customer give the same refusal, so cart ids cannot be probed.
- An order needs an idempotency key: a lowercase UUID 4. The provider opens at most one order per
  key. The same key for another cart is refused with `IdempotencyKeyReusedError`.
- Shipping (CC-P786): the provider lists the shipping rules for the region of the cart. A client
  picks one by name only; a rule outside that list and any client amount are refused.
- Order (CC-P787): the receipt carries the order total. A provider refuses an order whose total
  differs from the cart quotation with `OrderTotalMismatchError` and keeps no order.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from platform_core.sdk.business_documents import (
	OPERATION_KEY,
	BusinessDocumentRequestError,
	_decimal,
	_text,
)

PROVIDER_HOOK = "cart_provider"
PRICE_FIELDS = frozenset({
	"rate", "price", "price_list_rate", "base_rate", "net_rate", "amount", "base_amount",
	"net_amount", "discount", "discount_amount", "discount_percentage", "margin_rate_or_amount",
	"total", "grand_total", "currency", "pricing_rules", "shipping_amount",
})
LINE_FIELDS = frozenset({"item_code", "qty"})
SHIPPING_FIELDS = frozenset({"shipping_rule"})


class CartError(Exception):
	"""Base error of the contract. `reason` is a stable code; the message is English source text."""

	http_status_code = 417
	reason = "invalid_request"


class ClientPriceRejectedError(CartError):
	reason = "client_price_rejected"


class CartAccessDeniedError(CartError):
	http_status_code = 403
	reason = "cart_not_owned"


class IdempotencyKeyRequiredError(CartError):
	reason = "idempotency_key_missing"


class IdempotencyKeyReusedError(CartError):
	http_status_code = 422
	reason = "idempotency_key_reused"


class ShippingRuleUnavailableError(CartError):
	http_status_code = 422
	reason = "shipping_rule_unavailable"


class OrderTotalMismatchError(CartError):
	http_status_code = 409
	reason = "order_total_mismatch"


class CartBackendUnavailableError(CartError):
	http_status_code = 503
	reason = "backend_not_installed"


@dataclass(frozen=True, slots=True)
class CartLine:
	item_code: str
	qty: str
	rate: str


@dataclass(frozen=True, slots=True)
class Cart:
	cart_id: str
	customer: str
	lines: tuple[CartLine, ...]
	shipping_rule: str = ""
	grand_total: str = ""


@dataclass(frozen=True, slots=True)
class ShippingOption:
	rule: str
	label: str


@dataclass(frozen=True, slots=True)
class OrderReceipt:
	order: str
	cart_id: str
	idempotency_key: str
	replayed: bool = False
	grand_total: str = ""


class CartProvider(Protocol):
	def customer_for_user(self, user: str) -> str | None: ...
	def get_cart(self, cart_id: str) -> Cart | None: ...
	def update_line(self, cart_id: str, item_code: str, qty: str) -> Cart: ...
	def place_order(self, cart_id: str, idempotency_key: str) -> OrderReceipt: ...
	def shipping_options(self, cart_id: str) -> tuple[ShippingOption, ...]: ...
	def apply_shipping(self, cart_id: str, rule: str) -> Cart: ...


def _checked(values: Mapping[str, object], allowed: frozenset[str]) -> Mapping[str, object]:
	if not isinstance(values, Mapping):
		raise CartError("The cart request must be an object.")
	priced = sorted(set(values) & PRICE_FIELDS)
	if priced:
		raise ClientPriceRejectedError(f"The server sets prices. Remove: {', '.join(priced)}.")
	unknown = sorted(set(values) - allowed)
	if unknown:
		raise CartError(f"The cart request does not accept: {', '.join(unknown)}.")
	return values


class CartService:
	"""The service a module uses for the session user's cart."""

	def __init__(self, provider: CartProvider | None, user: str):
		self._provider = provider
		self._user = user

	def _owned(self, cart_id: object) -> CartProvider:
		if self._provider is None:
			raise CartBackendUnavailableError("No webshop serves this site. The cart was not changed.")
		customer = None if self._user in (None, "", "Guest") else self._provider.customer_for_user(self._user)
		cart = self._provider.get_cart(cart_id) if isinstance(cart_id, str) and cart_id else None
		if not customer or cart is None or cart.customer != customer:
			raise CartAccessDeniedError("The cart does not belong to the session customer.")
		return self._provider

	def update_line(self, cart_id: str, line: Mapping[str, object]) -> Cart:
		"""Set the quantity of one item. The provider prices the line on the server."""
		_checked(line, LINE_FIELDS)
		try:
			item_code = _text(line, "item_code", required=True)
			qty = _decimal(line.get("qty"), "qty", positive=False)
		except BusinessDocumentRequestError as error:
			raise CartError(str(error)) from error
		return self._owned(cart_id).update_line(cart_id, item_code, qty)

	def shipping_options(self, cart_id: str) -> tuple[ShippingOption, ...]:
		"""The shipping rules the webshop offers for the region of the cart's shipping address."""
		return tuple(self._owned(cart_id).shipping_options(cart_id))

	def apply_shipping(self, cart_id: str, choice: Mapping[str, object]) -> Cart:
		"""Apply one listed shipping rule. The provider prices the shipping on the server."""
		try:
			rule = _text(_checked(choice, SHIPPING_FIELDS), "shipping_rule", required=True)
		except BusinessDocumentRequestError as error:
			raise CartError(str(error)) from error
		provider = self._owned(cart_id)
		if rule not in {option.rule for option in provider.shipping_options(cart_id)}:
			raise ShippingRuleUnavailableError("The shipping rule does not serve the region of this cart.")
		return provider.apply_shipping(cart_id, rule)

	def place_order(self, cart_id: str, idempotency_key: str | None) -> OrderReceipt:
		"""Open one order for the cart and key, or return the order the key opened before."""
		if not isinstance(idempotency_key, str) or not OPERATION_KEY.fullmatch(idempotency_key):
			raise IdempotencyKeyRequiredError("Every order needs an idempotency key: a lowercase UUID 4.")
		receipt = self._owned(cart_id).place_order(cart_id, idempotency_key)
		if not isinstance(receipt, OrderReceipt) or receipt.idempotency_key != idempotency_key:
			raise TypeError("The cart provider returned a receipt for another request.")
		if receipt.cart_id != cart_id:
			raise IdempotencyKeyReusedError("The idempotency key was used for another cart.")
		return receipt


def resolve_provider(paths: list[str], loader: Callable[[str], object]) -> CartProvider | None:
	unique = list(dict.fromkeys(path for path in paths if isinstance(path, str) and path))
	if len(unique) > 1:
		raise CartBackendUnavailableError("More than one webshop cart provider is installed on this site.")
	return loader(unique[0])() if unique else None


def current_cart() -> CartService:
	"""The cart service for the current site and session user."""
	import frappe

	provider = resolve_provider(frappe.get_hooks(PROVIDER_HOOK) or [], frappe.get_attr)
	return CartService(provider, frappe.session.user)
