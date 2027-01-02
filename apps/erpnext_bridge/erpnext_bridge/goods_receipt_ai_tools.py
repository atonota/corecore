# SPDX-License-Identifier: MIT
"""AI write tool declarations for partial Purchase Receipt recording (CC-P691 / HYB-LOG02)."""

from __future__ import annotations

import uuid

import frappe
from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.goods_receipt import (
	COMPANY_DOCTYPE,
	PURCHASE_ORDER_DOCTYPE,
	PURCHASE_RECEIPT_DOCTYPE,
	WAREHOUSE_DOCTYPE,
	ErpnextGoodsReceiptGateway,
	record_partial_receipt_for_site,
)

TOOL_PATH = "erpnext_bridge.goods_receipt_ai_tools"


class PartialReceiptLineInput(BaseModel):
	"""One delivered line in a partial Purchase Receipt proposal."""

	model_config = ConfigDict(strict=True, extra="forbid")
	item_code: str = Field(min_length=1, max_length=140)
	qty: str = Field(min_length=1, max_length=40)
	purchase_order_item: str | None = Field(default=None, min_length=1, max_length=140)


class PartialPurchaseReceiptArguments(BaseModel):
	"""Arguments for proposing a partial Purchase Receipt against a submitted Purchase Order."""

	model_config = ConfigDict(strict=True, extra="forbid")
	purchase_order: str = Field(min_length=1, max_length=140)
	warehouse: str = Field(min_length=1, max_length=140)
	items: list[PartialReceiptLineInput] = Field(min_length=1, max_length=100)
	posting_date: str | None = Field(default=None, min_length=10, max_length=10)
	supplier_delivery_note: str | None = Field(default=None, min_length=1, max_length=140)


def preview_partial_purchase_receipt(
	purchase_order: str,
	warehouse: str,
	items: list,
	posting_date: str | None = None,
	supplier_delivery_note: str | None = None,
) -> dict:
	"""Preview a partial Purchase Receipt proposal without writing records or moving stock."""
	order = frappe.get_doc(PURCHASE_ORDER_DOCTYPE, purchase_order)
	order.check_permission("read")
	frappe.has_permission(COMPANY_DOCTYPE, "read", doc=order.company, throw=True)
	frappe.has_permission(WAREHOUSE_DOCTYPE, "read", doc=warehouse, throw=True)
	frappe.has_permission(PURCHASE_RECEIPT_DOCTYPE, "create", throw=True)
	frappe.has_permission(PURCHASE_RECEIPT_DOCTYPE, "submit", throw=True)
	ErpnextGoodsReceiptGateway(frappe_module=frappe)._verify_company_warehouse(warehouse, order.company)
	return {
		"action": "create",
		"summary": f"Record partial Purchase Receipt for {order.name} into {warehouse}",
		"target_doctype": PURCHASE_RECEIPT_DOCTYPE,
		"details": {
			"purchase_order": order.name,
			"warehouse": warehouse,
			"line_count": len(items),
			"posting_date": posting_date or "",
			"supplier_delivery_note": supplier_delivery_note or "",
		},
	}


def execute_partial_purchase_receipt(
	purchase_order: str,
	warehouse: str,
	items: list,
	posting_date: str | None = None,
	supplier_delivery_note: str | None = None,
) -> dict:
	"""Record the partial Purchase Receipt after human proposal approval."""
	rows = [row.model_dump(exclude_none=True) if hasattr(row, "model_dump") else dict(row) for row in items]
	return record_partial_receipt_for_site(
		purchase_order=purchase_order,
		warehouse=warehouse,
		items=rows,
		posting_date=posting_date,
		supplier_delivery_note=supplier_delivery_note,
		operation_key=str(uuid.uuid4()),
		frappe_module=frappe,
	)


def declarations() -> list[dict]:
	"""Return AI write tool declarations for partial ERPNext Purchase Receipts."""
	return [
		{
			"name": "record_partial_purchase_receipt",
			"description": "Propose recording a partial Purchase Receipt from a submitted Purchase Order into a company warehouse.",
			"kind": "write",
			"arguments": f"{TOOL_PATH}.PartialPurchaseReceiptArguments",
			"preview": f"{TOOL_PATH}.preview_partial_purchase_receipt",
			"handler": f"{TOOL_PATH}.execute_partial_purchase_receipt",
		}
	]
