# SPDX-License-Identifier: MIT
"""AI write tool declarations of the ERPNext purchasing bridge (CC-P383).

Every tool here has `kind="write"`, so the shared proposal layer opens a pending proposal and
executes nothing until a signed-in human approves it. When no model is configured on the site,
manual endpoints and field schemas continue working without calling any model.
"""

from __future__ import annotations

import uuid

import frappe
from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.purchasing import (
	PURCHASE_INVOICE_DOCTYPE,
	PURCHASE_ORDER_DOCTYPE,
	RFQ_DOCTYPE,
	SUPPLIER_QUOTATION_DOCTYPE,
	ErpnextPurchasingService,
)

TOOL_PATH = "erpnext_bridge.ai_tools"


class RequestedLineInput(BaseModel):
	"""One requested item row for a Request for Quotation proposal."""

	model_config = ConfigDict(strict=True, extra="forbid")
	item_code: str = Field(min_length=1, max_length=140)
	qty: str = Field(min_length=1, max_length=40)
	description: str | None = Field(default=None, max_length=140)


class RequestForQuotationArguments(BaseModel):
	"""Arguments for proposing a draft Request for Quotation."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	supplier: str = Field(min_length=1, max_length=140)
	supplier_email: str = Field(min_length=3, max_length=140)
	schedule_date: str = Field(min_length=10, max_length=10)
	items: list[RequestedLineInput] = Field(min_length=1, max_length=100)
	message_for_supplier: str | None = Field(default=None, max_length=1000)


class SendRequestForQuotationArguments(BaseModel):
	"""Arguments for proposing supplier delivery of an existing Request for Quotation."""

	model_config = ConfigDict(strict=True, extra="forbid")
	request_for_quotation: str = Field(min_length=1, max_length=140)


class PurchaseOrderFromQuotationArguments(BaseModel):
	"""Arguments for proposing conversion of a Supplier Quotation into a Purchase Order draft."""

	model_config = ConfigDict(strict=True, extra="forbid")
	supplier_quotation: str = Field(min_length=1, max_length=140)
	schedule_date: str | None = Field(default=None, min_length=10, max_length=10)


class PurchaseInvoiceFromOrderArguments(BaseModel):
	"""Arguments for proposing conversion of a Purchase Order into a non-stock Purchase Invoice draft."""

	model_config = ConfigDict(strict=True, extra="forbid")
	purchase_order: str = Field(min_length=1, max_length=140)
	bill_no: str | None = Field(default=None, max_length=140)
	posting_date: str | None = Field(default=None, min_length=10, max_length=10)
	due_date: str | None = Field(default=None, min_length=10, max_length=10)


def preview_request_for_quotation(
	company: str,
	supplier: str,
	supplier_email: str,
	schedule_date: str,
	items: list,
	message_for_supplier: str | None = None,
) -> dict:
	"""Preview a draft Request for Quotation without writing or contacting the supplier."""
	frappe.has_permission(RFQ_DOCTYPE, "create", throw=True)
	frappe.has_permission("Company", "read", doc=company, throw=True)
	return {
		"action": "create",
		"summary": f"Open draft Request for Quotation for {supplier} ({len(items)} items)",
		"target_doctype": RFQ_DOCTYPE,
		"details": {
			"company": company,
			"supplier": supplier,
			"supplier_email": supplier_email,
			"schedule_date": schedule_date,
			"message_for_supplier": message_for_supplier or "",
		},
	}


def execute_request_for_quotation(
	company: str,
	supplier: str,
	supplier_email: str,
	schedule_date: str,
	items: list,
	message_for_supplier: str | None = None,
) -> dict:
	"""Create the draft Request for Quotation after human proposal approval."""
	rows = [row.model_dump(exclude_none=True) if hasattr(row, "model_dump") else dict(row) for row in items]
	return ErpnextPurchasingService().create_request_for_quotation(
		company=company,
		supplier=supplier,
		supplier_email=supplier_email,
		schedule_date=schedule_date,
		items=rows,
		message_for_supplier=message_for_supplier,
		operation_key=str(uuid.uuid4()),
	)


def preview_send_request_for_quotation(request_for_quotation: str) -> dict:
	"""Preview sending a Request for Quotation so a human approves supplier delivery."""
	rfq = frappe.get_doc(RFQ_DOCTYPE, request_for_quotation)
	rfq.check_permission("submit")
	frappe.has_permission("Company", "read", doc=rfq.company, throw=True)
	return {
		"action": "submit",
		"summary": f"Submit Request for Quotation {rfq.name} and notify supplier",
		"target_doctype": RFQ_DOCTYPE,
		"target_name": rfq.name,
		"target_version": str(rfq.modified),
	}


def execute_send_request_for_quotation(request_for_quotation: str) -> dict:
	"""Submit and dispatch the Request for Quotation in the approving human's session."""
	return ErpnextPurchasingService().decide_request_for_quotation(
		request_for_quotation=request_for_quotation,
		approved=True,
	)


def preview_purchase_order_from_quotation(
	supplier_quotation: str, schedule_date: str | None = None
) -> dict:
	"""Preview converting a submitted Supplier Quotation into one Purchase Order draft."""
	quotation = frappe.get_doc(SUPPLIER_QUOTATION_DOCTYPE, supplier_quotation)
	quotation.check_permission("read")
	frappe.has_permission(PURCHASE_ORDER_DOCTYPE, "create", throw=True)
	frappe.has_permission("Company", "read", doc=quotation.company, throw=True)
	return {
		"action": "create",
		"summary": f"Convert Supplier Quotation {quotation.name} into a Purchase Order draft",
		"target_doctype": PURCHASE_ORDER_DOCTYPE,
		"details": {"supplier_quotation": quotation.name, "schedule_date": schedule_date or ""},
	}


def execute_purchase_order_from_quotation(
	supplier_quotation: str, schedule_date: str | None = None
) -> dict:
	"""Convert the submitted Supplier Quotation into one draft Purchase Order after human approval."""
	return ErpnextPurchasingService().create_purchase_order_from_quotation(
		supplier_quotation=supplier_quotation,
		schedule_date=schedule_date,
		operation_key=str(uuid.uuid4()),
	)


def preview_purchase_invoice_from_order(
	purchase_order: str,
	bill_no: str | None = None,
	posting_date: str | None = None,
	due_date: str | None = None,
) -> dict:
	"""Preview converting a submitted Purchase Order into a non-stock Purchase Invoice draft."""
	order = frappe.get_doc(PURCHASE_ORDER_DOCTYPE, purchase_order)
	order.check_permission("read")
	frappe.has_permission(PURCHASE_INVOICE_DOCTYPE, "create", throw=True)
	frappe.has_permission("Company", "read", doc=order.company, throw=True)
	return {
		"action": "create",
		"summary": f"Open non-stock Purchase Invoice draft from Purchase Order {order.name}",
		"target_doctype": PURCHASE_INVOICE_DOCTYPE,
		"details": {
			"purchase_order": order.name,
			"bill_no": bill_no or "",
			"posting_date": posting_date or "",
			"due_date": due_date or "",
		},
	}


def execute_purchase_invoice_from_order(
	purchase_order: str,
	bill_no: str | None = None,
	posting_date: str | None = None,
	due_date: str | None = None,
) -> dict:
	"""Open the non-stock Purchase Invoice draft from the Purchase Order after human approval."""
	return ErpnextPurchasingService().create_purchase_invoice_from_order(
		purchase_order=purchase_order,
		bill_no=bill_no,
		posting_date=posting_date,
		due_date=due_date,
		operation_key=str(uuid.uuid4()),
	)


def declarations() -> list[dict]:
	"""Return AI tool declarations for the ERPNext purchasing flow."""
	return [
		{
			"name": "create_request_for_quotation",
			"description": "Propose a draft Request for Quotation without sending supplier messages.",
			"kind": "write",
			"arguments": f"{TOOL_PATH}.RequestForQuotationArguments",
			"preview": f"{TOOL_PATH}.preview_request_for_quotation",
			"handler": f"{TOOL_PATH}.execute_request_for_quotation",
		},
		{
			"name": "send_request_for_quotation",
			"description": "Propose submitting a Request for Quotation so a human approves supplier delivery.",
			"kind": "write",
			"destructive": True,
			"versioned": True,
			"arguments": f"{TOOL_PATH}.SendRequestForQuotationArguments",
			"preview": f"{TOOL_PATH}.preview_send_request_for_quotation",
			"handler": f"{TOOL_PATH}.execute_send_request_for_quotation",
		},
		{
			"name": "create_purchase_order_from_quotation",
			"description": "Propose converting a submitted Supplier Quotation into one Purchase Order draft.",
			"kind": "write",
			"arguments": f"{TOOL_PATH}.PurchaseOrderFromQuotationArguments",
			"preview": f"{TOOL_PATH}.preview_purchase_order_from_quotation",
			"handler": f"{TOOL_PATH}.execute_purchase_order_from_quotation",
		},
		{
			"name": "create_purchase_invoice_from_order",
			"description": "Propose opening a Purchase Invoice draft from a Purchase Order without changing stock.",
			"kind": "write",
			"arguments": f"{TOOL_PATH}.PurchaseInvoiceFromOrderArguments",
			"preview": f"{TOOL_PATH}.preview_purchase_invoice_from_order",
			"handler": f"{TOOL_PATH}.execute_purchase_invoice_from_order",
		},
	]
