# SPDX-License-Identifier: MIT
"""Item variants served through ERPNext Item (CC-P661).

ERPNext owns the data. The bridge calls the built-in `erpnext.controllers.item_variant`
functions and adds only two proven gaps: `create_variant` silently drops unknown attributes and
accepts a partial combination, and the stock flag follows the editable Item Variant Settings.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from platform_core.sdk.business_documents import BusinessBackendUnavailableError, BusinessDocumentRequestError

ITEM_DOCTYPE = "Item"
BIN_DOCTYPE = "Bin"
INVALID_COMBINATION = "invalid_variant_combination"
VARIANT_CONTROLLER = "erpnext.controllers.item_variant"
BIN_FIELDS = ["warehouse", "actual_qty", "reserved_qty", "projected_qty"]


def _clean_name(raw: object, label: str) -> str:
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 140:
		raise BusinessDocumentRequestError(f"The {label} field must be text of 1 to 140 characters.")
	return raw.strip()


class ItemVariantService:
	"""Find or create one ERPNext Item variant per attribute combination and read its own stock."""

	def __init__(self, frappe_module=None):
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module

	def _require_erpnext(self) -> None:
		frappe = self._frappe
		if "erpnext" not in (frappe.get_installed_apps() or []):
			message = frappe._("ERPNext is not installed on this site. The {0} record was not created.")
			raise BusinessBackendUnavailableError(message.format(ITEM_DOCTYPE))

	def _controller(self, name: str):
		self._require_erpnext()
		return self._frappe.get_attr(f"{VARIANT_CONTROLLER}.{name}")

	def _refuse(self, message: str):
		raise BusinessDocumentRequestError(self._frappe._(message), reason=INVALID_COMBINATION)

	def ensure_variant(self, *, template: str, attributes: object) -> dict:
		"""Return the variant of `template` for `attributes`; create it only when none matches."""
		frappe = self._frappe
		template_code = _clean_name(template, "template")
		parsed = json.loads(attributes) if isinstance(attributes, str) else attributes
		if not isinstance(parsed, Mapping) or not all(isinstance(v, str) and v.strip() for v in parsed.values()):
			self._refuse("The attributes field must map each attribute to one value.")
		wanted = {_clean_name(name, "attribute"): choice.strip() for name, choice in parsed.items()}
		frappe.has_permission(ITEM_DOCTYPE, "create", throw=True)
		source = frappe.get_doc(ITEM_DOCTYPE, template_code)
		frappe.has_permission(ITEM_DOCTYPE, "read", doc=source, throw=True)
		if not int(source.get("has_variants") or 0):
			self._refuse("The template item does not allow variants.")
		# ERPNext create_variant keeps only the template's attributes, so demand the exact set.
		if set(wanted) != {row.get("attribute") for row in source.get("attributes") or []}:
			self._refuse("Give one value for every attribute of the template item and no other.")
		try:
			self._controller("validate_item_variant_attributes")(source, wanted)
		except frappe.ValidationError as invalid:
			raise BusinessDocumentRequestError(str(invalid), reason=INVALID_COMBINATION) from invalid
		existing = self._controller("get_variant")(template_code, wanted)
		if existing:
			return self._reply(frappe.get_doc(ITEM_DOCTYPE, existing), created=False)
		variant = self._controller("create_variant")(template_code, wanted)
		# A service template stays a service even if Item Variant Settings stop copying the flag.
		variant.is_stock_item = int(source.get("is_stock_item") or 0)
		variant.insert()
		return self._reply(variant, created=True)

	def variant_stock(self, *, item_code: str) -> dict:
		"""Read the Bin rows of one variant; a non-stock variant needs and reports no stock."""
		frappe = self._frappe
		self._require_erpnext()
		variant = frappe.get_doc(ITEM_DOCTYPE, _clean_name(item_code, "item_code"))
		frappe.has_permission(ITEM_DOCTYPE, "read", doc=variant, throw=True)
		reply = self._reply(variant, created=False)
		reply.pop("created")
		reply["stock_required"] = reply["is_stock_item"]
		# list-limit: ERPNext keeps one Bin row per warehouse for this single item code.
		reply["warehouses"] = (
			frappe.get_list(BIN_DOCTYPE, filters={"item_code": variant.get("item_code")}, fields=BIN_FIELDS)
			if reply["is_stock_item"]
			else []
		)
		return reply

	@staticmethod
	def _reply(variant, *, created: bool) -> dict:
		return {
			"item_code": variant.get("item_code"),
			"template": variant.get("variant_of"),
			"attributes": {row.get("attribute"): row.get("attribute_value") for row in variant.get("attributes") or []},
			"is_stock_item": bool(int(variant.get("is_stock_item") or 0)),
			"created": created,
		}
