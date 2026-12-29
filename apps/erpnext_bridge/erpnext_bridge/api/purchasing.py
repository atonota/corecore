# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoints of the ERPNext purchasing bridge (CC-P383)."""

from __future__ import annotations

import frappe
from frappe import _

from platform_core.sdk.business_documents import BusinessDocumentRequestError

from erpnext_bridge.purchasing import (
	PURCHASE_INVOICE_DOCTYPE,
	PURCHASE_ORDER_DOCTYPE,
	RFQ_DOCTYPE,
	SUBMITTABLE_PURCHASING_DOCTYPES,
	SUPPLIER_QUOTATION_DOCTYPE,
	ErpnextPurchasingService,
)


def _require_signed_in_caller() -> None:
	session_obj = getattr(frappe, "session", None)
	session_user = getattr(session_obj, "user", None)
	if not isinstance(session_user, str) or session_user in ("", "Guest"):
		raise frappe.PermissionError


@frappe.whitelist(methods=["POST"])
def create_request_for_quotation(
	company: str,
	supplier: str,
	supplier_email: str,
	schedule_date: str,
	items: object,
	message_for_supplier: str | None = None,
	operation_key: str | None = None,
) -> dict:
	"""Open one draft Request for Quotation awaiting human approval without messaging the supplier."""
	_require_signed_in_caller()
	if not frappe.has_permission(RFQ_DOCTYPE, "create"):
		frappe.throw(
			_("You do not have permission to create a request for quotation."),
			frappe.PermissionError,
		)
	return ErpnextPurchasingService(frappe_module=frappe).create_request_for_quotation(
		company=company,
		supplier=supplier,
		supplier_email=supplier_email,
		schedule_date=schedule_date,
		items=items,
		message_for_supplier=message_for_supplier,
		operation_key=operation_key,
	)


@frappe.whitelist(methods=["POST"])
def decide_request_for_quotation(request_for_quotation: str, approved: object) -> dict:
	"""Record a signed-in human's approval or rejection for sending a Request for Quotation."""
	_require_signed_in_caller()
	if not frappe.has_permission(RFQ_DOCTYPE, "write"):
		frappe.throw(
			_("You do not have permission to update a request for quotation."),
			frappe.PermissionError,
		)
	return ErpnextPurchasingService(frappe_module=frappe).decide_request_for_quotation(
		request_for_quotation=request_for_quotation,
		approved=approved,
	)


@frappe.whitelist(methods=["POST"])
def create_supplier_quotation_from_rfq(
	request_for_quotation: str,
	supplier: str,
	rates: object = None,
	operation_key: str | None = None,
) -> dict:
	"""Open one draft Supplier Quotation from an approved Request for Quotation using ERPNext."""
	_require_signed_in_caller()
	if not frappe.has_permission(SUPPLIER_QUOTATION_DOCTYPE, "create"):
		frappe.throw(
			_("You do not have permission to create a supplier quotation."),
			frappe.PermissionError,
		)
	return ErpnextPurchasingService(frappe_module=frappe).create_supplier_quotation_from_rfq(
		request_for_quotation=request_for_quotation,
		supplier=supplier,
		rates=rates,
		operation_key=operation_key,
	)


@frappe.whitelist(methods=["POST"])
def create_purchase_order_from_quotation(
	supplier_quotation: str,
	schedule_date: str | None = None,
	operation_key: str | None = None,
) -> dict:
	"""Convert a submitted Supplier Quotation into one draft Purchase Order using ERPNext."""
	_require_signed_in_caller()
	if not frappe.has_permission(PURCHASE_ORDER_DOCTYPE, "create"):
		frappe.throw(
			_("You do not have permission to create a purchase order."),
			frappe.PermissionError,
		)
	return ErpnextPurchasingService(frappe_module=frappe).create_purchase_order_from_quotation(
		supplier_quotation=supplier_quotation,
		schedule_date=schedule_date,
		operation_key=operation_key,
	)


@frappe.whitelist(methods=["POST"])
def create_purchase_invoice_from_order(
	purchase_order: str,
	bill_no: str | None = None,
	bill_date: str | None = None,
	posting_date: str | None = None,
	due_date: str | None = None,
	operation_key: str | None = None,
) -> dict:
	"""Convert a submitted Purchase Order into one draft Purchase Invoice without changing stock."""
	_require_signed_in_caller()
	if not frappe.has_permission(PURCHASE_INVOICE_DOCTYPE, "create"):
		frappe.throw(
			_("You do not have permission to create a purchase invoice."),
			frappe.PermissionError,
		)
	return ErpnextPurchasingService(frappe_module=frappe).create_purchase_invoice_from_order(
		purchase_order=purchase_order,
		bill_no=bill_no,
		bill_date=bill_date,
		posting_date=posting_date,
		due_date=due_date,
		operation_key=operation_key,
	)


@frappe.whitelist(methods=["POST"])
def submit_purchasing_document(doctype: str, name: str) -> dict:
	"""Submit a draft Supplier Quotation, Purchase Order or non-stock Purchase Invoice."""
	_require_signed_in_caller()
	if not isinstance(doctype, str) or doctype.strip() not in SUBMITTABLE_PURCHASING_DOCTYPES:
		raise BusinessDocumentRequestError(
			_("Only Supplier Quotation, Purchase Order and Purchase Invoice can be submitted here.")
		)
	if not frappe.has_permission(doctype.strip(), "submit"):
		frappe.throw(
			_("You do not have permission to submit this purchasing document."),
			frappe.PermissionError,
		)
	return ErpnextPurchasingService(frappe_module=frappe).submit_purchasing_document(
		doctype=doctype, name=name
	)
