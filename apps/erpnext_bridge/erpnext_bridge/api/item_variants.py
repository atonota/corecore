# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoints for ERPNext item variants (CC-P661)."""

from __future__ import annotations

import frappe

from erpnext_bridge.item_variants import ITEM_DOCTYPE, ItemVariantService


def _require_signed_in() -> None:
	if getattr(frappe.session, "user", "Guest") in ("", "Guest"):
		raise frappe.PermissionError


@frappe.whitelist(methods=["POST"])
def ensure_item_variant(template: str, attributes: object) -> dict:
	"""Return the ERPNext Item variant for the attribute values; create it only when none matches."""
	_require_signed_in()
	if not frappe.has_permission(ITEM_DOCTYPE, "create"):
		frappe.throw(frappe._("You do not have permission to use item variants."), frappe.PermissionError)
	return ItemVariantService(frappe_module=frappe).ensure_variant(template=template, attributes=attributes)


@frappe.whitelist(methods=["GET"])
def get_item_variant_stock(item_code: str) -> dict:
	"""Read the warehouse stock of one item variant; a service variant needs no stock."""
	_require_signed_in()
	if not frappe.has_permission(ITEM_DOCTYPE, "read"):
		frappe.throw(frappe._("You do not have permission to use item variants."), frappe.PermissionError)
	return ItemVariantService(frappe_module=frappe).variant_stock(item_code=item_code)
