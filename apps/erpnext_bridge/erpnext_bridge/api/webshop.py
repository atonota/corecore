# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint of the Webshop cart: quotation to order (CC-P787)."""

from __future__ import annotations

from dataclasses import asdict

import frappe

from platform_core.sdk.cart import CartError, current_cart


# The SDK CartService refuses Guest and any cart outside the session customer's open Webshop cart.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def place_order(cart_id: str, idempotency_key: str | None = None) -> dict:
	"""Turn the session customer's cart quotation into one Sales Order per idempotency key."""
	# Frappe can drop extra arguments before calling the method. Inspect the original input.
	if set(frappe.form_dict) - {"cmd", "cart_id", "idempotency_key"}:
		raise CartError("Only the cart ID and idempotency key are accepted.")
	key = idempotency_key or frappe.get_request_header("Idempotency-Key")
	return asdict(current_cart().place_order(cart_id, key))
