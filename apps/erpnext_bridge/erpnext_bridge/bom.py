# SPDX-License-Identifier: MIT
"""Read an ERPNext 16 bill of materials tree through the BOM document (CC-P685).

ERPNext stays the only owner of the tree. The service reads `BOM` and its `BOM Item` rows through
`frappe.get_doc` and `frappe.get_list` with the caller's permissions, and never stores a copy.
Quantities and units are returned as ERPNext keeps them, without rescaling. An inactive or
unsubmitted BOM is refused at the root and never expanded below it.
"""

from __future__ import annotations

from platform_core.sdk.business_documents import BusinessDocumentRequestError

from erpnext_bridge.accounting import _clean_text, _decimal_text
from erpnext_bridge.gateway import ErpnextDocumentGateway

BOM_DOCTYPE = "BOM"
COMPANY_DOCTYPE = "Company"
MAX_DEPTH = 10


class InactiveBomError(BusinessDocumentRequestError):
	"""The requested BOM is not active and submitted in ERPNext. Nothing was read as active."""

	reason = "inactive_bom"


def _is_active(bom_doc) -> bool:
	return bool(bom_doc.get("is_active")) and bom_doc.get("docstatus") == 1


class ErpnextBomService:
	"""Read the active bill of materials of an item from ERPNext with record permissions."""

	def __init__(self, frappe_module=None) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module

	def _refuse(self):
		frappe = self._frappe
		return frappe.PermissionError(frappe._("You do not have permission to read this bill of materials."))

	def _read(self, doctype: str, name: str):
		frappe = self._frappe
		try:
			record = frappe.get_doc(doctype, name)
		except getattr(frappe, "DoesNotExistError", LookupError) as missing:
			raise self._refuse() from missing
		if not frappe.has_permission(doctype, "read", doc=record, throw=False):
			raise self._refuse()
		return record

	def get_bill_of_materials(self, *, company: str, item_code: str, bom: str | None = None) -> dict:
		"""CC-P685-A/B: return the active BOM tree of `item_code` with ERPNext quantities and units."""
		frappe = self._frappe
		user = getattr(getattr(frappe, "session", None), "user", None)
		if not user or user == "Guest" or not frappe.has_permission(BOM_DOCTYPE, "read", throw=False):
			raise self._refuse()
		ErpnextDocumentGateway(frappe_module=frappe).require_erpnext("bom")
		clean_company, clean_item = _clean_text(company, "company"), _clean_text(item_code, "item_code")
		clean_bom = _clean_text(bom, "bom", required=False)
		self._read(COMPANY_DOCTYPE, clean_company)
		if clean_bom is None:
			defaults = frappe.get_list(
				BOM_DOCTYPE,
				filters={"item": clean_item, "company": clean_company, "is_active": 1, "is_default": 1, "docstatus": 1},
				fields=["name"],
				limit_page_length=1,
			)
			if not defaults:
				raise InactiveBomError(frappe._("This item has no active default bill of materials."))
			clean_bom = defaults[0]["name"]
		root = self._read(BOM_DOCTYPE, clean_bom)
		if root.get("company") != clean_company or root.get("item") != clean_item:
			raise self._refuse()
		if not _is_active(root):
			raise InactiveBomError(frappe._("This bill of materials is not active."))
		return {"company": clean_company, "item": clean_item, "bom": self._node(root, (root.name,))}

	def _node(self, bom_doc, path: tuple[str, ...]) -> dict:
		return {
			"bom": bom_doc.name,
			"item": bom_doc.get("item"),
			"quantity": _decimal_text(bom_doc.get("quantity")),
			"uom": bom_doc.get("uom"),
			"is_active": True,
			"components": [self._component(row, path, bom_doc.get("company")) for row in bom_doc.get("items") or ()],
		}

	def _component(self, row, path: tuple[str, ...], company: str) -> dict:
		entry = {
			"item": row.get("item_code"),
			"qty": _decimal_text(row.get("qty")),
			"uom": row.get("uom"),
			"stock_qty": _decimal_text(row.get("stock_qty")),
			"stock_uom": row.get("stock_uom"),
			"conversion_factor": _decimal_text(row.get("conversion_factor")),
			"bom": None,
			"inactive_bom": None,
		}
		child_name = row.get("bom_no")
		if not child_name or row.get("do_not_explode"):
			return entry
		if child_name in path or len(path) >= MAX_DEPTH:
			raise BusinessDocumentRequestError(self._frappe._("The bill of materials refers to itself or is too deep."))
		child = self._read(BOM_DOCTYPE, child_name)
		if child.get("company") != company:
			raise self._refuse()
		if _is_active(child):
			entry["bom"] = self._node(child, (*path, child_name))
		else:
			entry["inactive_bom"] = child_name
		return entry
