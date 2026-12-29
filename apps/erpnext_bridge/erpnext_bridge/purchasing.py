# SPDX-License-Identifier: MIT
"""ERPNext purchasing flow: quotation requests, order conversion and purchase invoicing (CC-P383).

Uses ERPNext 16 built-in document conversion functions (`make_supplier_quotation_from_rfq`,
`make_purchase_order` and `make_purchase_invoice`), enforces company and record permissions,
requires a signed-in human session before sending a Request for Quotation to a supplier, and
keeps stock untouched (`update_stock = 0`) without opening receipt or stock documents.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation

from platform_core.sdk.business_documents import (
	MAX_LINES,
	MAX_TEXT,
	OPERATION_KEY,
	BusinessDocumentRequestError,
	DraftRequest,
	request_digest,
)

from erpnext_bridge.gateway import ErpnextDocumentGateway

BRIDGE_MODULE = "erpnext_bridge"
RFQ_DOCTYPE = "Request for Quotation"
SUPPLIER_QUOTATION_DOCTYPE = "Supplier Quotation"
PURCHASE_ORDER_DOCTYPE = "Purchase Order"
PURCHASE_INVOICE_DOCTYPE = "Purchase Invoice"
COMPANY_DOCTYPE = "Company"
SUPPLIER_DOCTYPE = "Supplier"
SUBMITTABLE_PURCHASING_DOCTYPES = frozenset(
	{SUPPLIER_QUOTATION_DOCTYPE, PURCHASE_ORDER_DOCTYPE, PURCHASE_INVOICE_DOCTYPE}
)

RFQ_KIND = "request_for_quotation"
SUPPLIER_QUOTATION_KIND = "supplier_quotation_from_rfq"
ORDER_FROM_QUOTATION_KIND = "purchase_order_from_quotation"
INVOICE_FROM_ORDER_KIND = "purchase_invoice_from_order"

RFQ_TO_QUOTATION_MAPPER = (
	"erpnext.buying.doctype.request_for_quotation.request_for_quotation.make_supplier_quotation_from_rfq"
)
QUOTATION_TO_ORDER_MAPPER = (
	"erpnext.buying.doctype.supplier_quotation.supplier_quotation.make_purchase_order"
)
ORDER_TO_INVOICE_MAPPER = "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_invoice"

DEFAULT_SUPPLIER_MESSAGE = "Please send your quotation for the listed items."
EMAIL_PATTERN = re.compile(r"^[^@\s\r\n]+@[^@\s\r\n]+\.[^@\s\r\n]+$")
RFQ_LINE_FIELDS = frozenset({"item_code", "qty", "schedule_date", "warehouse", "uom", "description"})


def _clean_text(raw: object, label: str, *, required: bool = True, limit: int = MAX_TEXT) -> str | None:
	if raw is None and not required:
		return None
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > limit:
		raise BusinessDocumentRequestError(f"The {label} field must be text of 1 to {limit} characters.")
	return raw.strip()


def _clean_date(raw: object, label: str, *, required: bool = True) -> str | None:
	if raw is None and not required:
		return None
	if not isinstance(raw, str):
		raise BusinessDocumentRequestError(f"The {label} field must be an ISO date such as 2026-12-28.")
	try:
		return date.fromisoformat(raw.strip()).isoformat()
	except ValueError as invalid:
		raise BusinessDocumentRequestError(
			f"The {label} field must be an ISO date such as 2026-12-28."
		) from invalid


def _clean_decimal(raw: object, label: str, *, positive: bool) -> str:
	if isinstance(raw, bool) or not isinstance(raw, str | int | Decimal):
		raise BusinessDocumentRequestError(f"The {label} field must be a decimal number written as text.")
	try:
		parsed = Decimal(str(raw).strip())
	except InvalidOperation as invalid:
		raise BusinessDocumentRequestError(
			f"The {label} field must be a decimal number written as text."
		) from invalid
	if not parsed.is_finite() or parsed < 0 or (positive and parsed == 0):
		rule = "above zero" if positive else "zero or more"
		raise BusinessDocumentRequestError(f"The {label} field must be {rule}.")
	return str(parsed)


def _clean_email(raw: object) -> str:
	address = _clean_text(raw, "supplier_email")
	if not address or not EMAIL_PATTERN.fullmatch(address):
		raise BusinessDocumentRequestError("The supplier_email field must be a valid e-mail address.")
	return address


def _clean_boolean(raw: object, label: str) -> bool:
	if isinstance(raw, bool):
		return raw
	if isinstance(raw, int) and raw in (0, 1):
		return bool(raw)
	if isinstance(raw, str) and raw.strip().lower() in {"true", "false", "1", "0"}:
		return raw.strip().lower() in {"true", "1"}
	raise BusinessDocumentRequestError(f"The {label} field must be true or false.")


def _clean_rfq_lines(raw_lines: object, default_schedule: str) -> list[dict[str, object]]:
	if not isinstance(raw_lines, list | tuple) or not raw_lines or len(raw_lines) > MAX_LINES:
		raise BusinessDocumentRequestError(f"The items list must hold 1 to {MAX_LINES} lines.")
	normalized: list[dict[str, object]] = []
	for entry in raw_lines:
		if not isinstance(entry, Mapping):
			raise BusinessDocumentRequestError("Each requested item line must be an object.")
		unknown = set(entry) - RFQ_LINE_FIELDS
		if unknown:
			raise BusinessDocumentRequestError(f"Item lines do not accept: {', '.join(sorted(unknown))}.")
		line_schedule = _clean_date(entry.get("schedule_date"), "schedule_date", required=False)
		uom_code = _clean_text(entry.get("uom"), "uom", required=False) or "Nos"
		line: dict[str, object] = {
			"item_code": _clean_text(entry.get("item_code"), "item_code"),
			"qty": _clean_decimal(entry.get("qty"), "qty", positive=True),
			"schedule_date": line_schedule or default_schedule,
			"uom": uom_code,
			"stock_uom": uom_code,
			"conversion_factor": "1",
		}
		warehouse = _clean_text(entry.get("warehouse"), "warehouse", required=False)
		if warehouse:
			line["warehouse"] = warehouse
		description = _clean_text(entry.get("description"), "description", required=False)
		if description:
			line["description"] = description
		normalized.append(line)
	return normalized


def _clean_rates(raw_rates: object) -> dict[str, str]:
	if raw_rates in (None, ""):
		return {}
	if not isinstance(raw_rates, Mapping):
		raise BusinessDocumentRequestError("The rates field must map item codes to decimal text rates.")
	checked: dict[str, str] = {}
	for code, rate_text in raw_rates.items():
		clean_code = _clean_text(code, "item_code")
		if clean_code:
			checked[clean_code] = _clean_decimal(rate_text, "rate", positive=False)
	return checked


class ErpnextPurchasingService:
	"""Execute the RFQ -> Supplier Quotation -> Purchase Order -> Purchase Invoice flow on ERPNext."""

	def __init__(self, frappe_module=None, gateway: ErpnextDocumentGateway | None = None):
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)

	def resolve_operation_key(self, explicit_key: object = None) -> str:
		"""Read and validate the lowercase UUID 4 key from `explicit_key` or `Idempotency-Key`."""
		candidate = explicit_key
		if candidate in (None, ""):
			header_reader = getattr(self._frappe, "get_request_header", None)
			if callable(header_reader):
				candidate = header_reader("Idempotency-Key")
		if not isinstance(candidate, str) or not OPERATION_KEY.fullmatch(candidate.strip()):
			raise BusinessDocumentRequestError(
				"Every purchasing write needs an operation key: a lowercase UUID 4.",
				reason="operation_key_missing",
			)
		return candidate.strip()

	def require_company_access(self, company_name: str) -> None:
		"""Check that the current user may access `company_name` on this tenant site."""
		self._frappe.has_permission(COMPANY_DOCTYPE, "read", doc=company_name, throw=True)

	def require_human_session(self, refusal: str | None = None) -> None:
		"""Allow only a signed-in human browser session; refuse guests, AI agents and token headers."""
		frappe = self._frappe
		local_ctx = getattr(frappe, "local", None)
		session_obj = getattr(frappe, "session", None)
		session_user = getattr(session_obj, "user", None)
		header_reader = getattr(frappe, "get_request_header", None)
		auth_header = header_reader("Authorization") if callable(header_reader) else None
		refusal = refusal or frappe._("Only a signed-in human may approve sending a request for quotation.")
		if (
			not isinstance(session_user, str)
			or session_user in ("", "Guest")
			or bool(getattr(local_ctx, "yz_agent", None))
			or bool(getattr(local_ctx, "mcp_oauth", None))
			# An AI specialist or the conductor runs inside the human's request (CC-P369).
			or bool(getattr(local_ctx, "yz_agent_scope", None))
			or bool(auth_header)
		):
			raise frappe.PermissionError(refusal)
		request_obj = getattr(local_ctx, "request", None)
		if request_obj is None:
			# A background job has no human in front of it.
			raise frappe.PermissionError(refusal)
		method = getattr(request_obj, "method", "POST")
		session_store = getattr(session_obj, "data", None)
		expected_csrf = session_store.get("csrf_token") if isinstance(session_store, Mapping) else None
		if method not in ("GET", "HEAD", "OPTIONS"):
			sent_csrf = header_reader("X-Frappe-CSRF-Token") if callable(header_reader) else None
			if not expected_csrf or not sent_csrf or not secrets.compare_digest(str(sent_csrf), str(expected_csrf)):
				raise frappe.PermissionError(refusal)

	def create_request_for_quotation(
		self,
		*,
		company: str,
		supplier: str,
		supplier_email: str,
		schedule_date: str,
		items: object,
		message_for_supplier: str | None = None,
		operation_key: str | None = None,
	) -> dict:
		"""Open one draft Request for Quotation awaiting human approval; never contact the supplier."""
		frappe = self._frappe
		self._gateway.require_erpnext(RFQ_KIND)
		key = self.resolve_operation_key(operation_key)
		clean_company = _clean_text(company, "company")
		clean_supplier = _clean_text(supplier, "supplier")
		clean_email = _clean_email(supplier_email)
		clean_schedule = _clean_date(schedule_date, "schedule_date")
		parsed_items = frappe.parse_json(items) if isinstance(items, str) else items
		clean_lines = _clean_rfq_lines(parsed_items, clean_schedule)
		note = (
			_clean_text(message_for_supplier, "message_for_supplier", required=False, limit=1000)
			or DEFAULT_SUPPLIER_MESSAGE
		)
		self.require_company_access(clean_company)
		frappe.has_permission(SUPPLIER_DOCTYPE, "read", doc=clean_supplier, throw=True)
		canonical = {
			"company": clean_company,
			"supplier": clean_supplier,
			"supplier_email": clean_email,
			"schedule_date": clean_schedule,
			"message_for_supplier": note,
			"items": clean_lines,
		}
		draft_request = DraftRequest(
			kind=RFQ_KIND,
			operation_key=key,
			values=canonical,
			module=BRIDGE_MODULE,
			digest=request_digest(RFQ_KIND, canonical),
		)

		def build_rfq():
			rfq = frappe.new_doc(RFQ_DOCTYPE)
			rfq.update(
				{
					"company": clean_company,
					"schedule_date": clean_schedule,
					"status": "Draft",
					"message_for_supplier": note,
					"suppliers": [
						{
							"supplier": clean_supplier,
							"email_id": clean_email,
							"send_email": 0,
							"email_sent": 0,
						}
					],
					"items": [
						{
							**line,
							"qty": float(Decimal(str(line["qty"]))),
							"conversion_factor": 1.0,
						}
						for line in clean_lines
					],
				}
			)
			return rfq

		receipt = self._gateway.run_once(draft_request, RFQ_DOCTYPE, build_rfq)
		return {
			"doctype": RFQ_DOCTYPE,
			"name": receipt.name,
			"company": clean_company,
			"supplier": clean_supplier,
			"status": "pending_approval",
			"email_sent": False,
			"operation_key": receipt.operation_key,
			"replayed": receipt.replayed,
		}

	def decide_request_for_quotation(self, *, request_for_quotation: str, approved: object) -> dict:
		"""Record a human approval or rejection for sending `request_for_quotation` to the supplier."""
		frappe = self._frappe
		self._gateway.require_erpnext(RFQ_KIND)
		self.require_human_session()
		rfq_name = _clean_text(request_for_quotation, "request_for_quotation")
		decision = _clean_boolean(approved, "approved")
		rfq = frappe.get_doc(RFQ_DOCTYPE, rfq_name)
		frappe.has_permission(RFQ_DOCTYPE, "read", doc=rfq, throw=True)
		frappe.has_permission(RFQ_DOCTYPE, "write", doc=rfq, throw=True)
		self.require_company_access(rfq.company)

		if not decision:
			if int(rfq.get("docstatus") or 0) != 0:
				raise BusinessDocumentRequestError(
					frappe._("A submitted request for quotation cannot be marked unapproved.")
				)
			for supplier_row in rfq.get("suppliers") or []:
				supplier_row["send_email"] = 0
			rfq.save()
			return {
				"doctype": RFQ_DOCTYPE,
				"name": rfq.name,
				"company": rfq.company,
				"approved": False,
				"email_sent": False,
				"status": "not_approved",
				"replayed": False,
			}

		frappe.has_permission(RFQ_DOCTYPE, "submit", doc=rfq, throw=True)
		if int(rfq.get("docstatus") or 0) == 1:
			return {
				"doctype": RFQ_DOCTYPE,
				"name": rfq.name,
				"company": rfq.company,
				"approved": True,
				"email_sent": True,
				"status": "sent",
				"replayed": True,
			}
		if int(rfq.get("docstatus") or 0) != 0:
			raise BusinessDocumentRequestError(
				frappe._("Cancelled requests for quotation cannot be sent.")
			)
		for supplier_row in rfq.get("suppliers") or []:
			if supplier_row.get("email_id"):
				supplier_row["send_email"] = 1
		rfq.save()
		# ERPNext 16 RequestforQuotation.on_submit() invokes send_to_supplier() for send_email=1 rows.
		rfq.submit()
		return {
			"doctype": RFQ_DOCTYPE,
			"name": rfq.name,
			"company": rfq.company,
			"approved": True,
			"email_sent": True,
			"status": "sent",
			"replayed": False,
		}

	def create_supplier_quotation_from_rfq(
		self,
		*,
		request_for_quotation: str,
		supplier: str,
		rates: object = None,
		operation_key: str | None = None,
	) -> dict:
		"""Convert an approved Request for Quotation into one draft Supplier Quotation."""
		frappe = self._frappe
		self._gateway.require_erpnext(SUPPLIER_QUOTATION_KIND)
		key = self.resolve_operation_key(operation_key)
		rfq_name = _clean_text(request_for_quotation, "request_for_quotation")
		clean_supplier = _clean_text(supplier, "supplier")
		parsed_rates = frappe.parse_json(rates) if isinstance(rates, str) else rates
		clean_rates = _clean_rates(parsed_rates)

		rfq = frappe.get_doc(RFQ_DOCTYPE, rfq_name)
		frappe.has_permission(RFQ_DOCTYPE, "read", doc=rfq, throw=True)
		self.require_company_access(rfq.company)
		frappe.has_permission(SUPPLIER_DOCTYPE, "read", doc=clean_supplier, throw=True)
		if int(rfq.get("docstatus") or 0) != 1:
			raise BusinessDocumentRequestError(
				frappe._("The request for quotation must be approved before opening a supplier quotation."),
				reason="source_not_submitted",
			)

		canonical = {
			"request_for_quotation": rfq_name,
			"supplier": clean_supplier,
			"rates": clean_rates,
		}
		draft_request = DraftRequest(
			kind=SUPPLIER_QUOTATION_KIND,
			operation_key=key,
			values=canonical,
			module=BRIDGE_MODULE,
			digest=request_digest(SUPPLIER_QUOTATION_KIND, canonical),
		)
		mapper = frappe.get_attr(RFQ_TO_QUOTATION_MAPPER)

		def build_quotation():
			mapped = mapper(rfq_name, for_supplier=clean_supplier)
			for line in mapped.get("items") or []:
				code = line.get("item_code")
				if code in clean_rates:
					line["rate"] = float(Decimal(clean_rates[code]))
			return mapped

		receipt = self._gateway.run_once(draft_request, SUPPLIER_QUOTATION_DOCTYPE, build_quotation)
		opened = frappe.get_doc(SUPPLIER_QUOTATION_DOCTYPE, receipt.name)
		return {
			"doctype": SUPPLIER_QUOTATION_DOCTYPE,
			"name": receipt.name,
			"company": opened.company,
			"supplier": opened.supplier,
			"source_rfq": rfq_name,
			"total": opened.get("total", 0.0),
			"grand_total": opened.get("grand_total", 0.0),
			"operation_key": receipt.operation_key,
			"replayed": receipt.replayed,
		}

	def create_purchase_order_from_quotation(
		self,
		*,
		supplier_quotation: str,
		schedule_date: str | None = None,
		operation_key: str | None = None,
	) -> dict:
		"""CC-P383-A: convert a submitted Supplier Quotation into one draft Purchase Order."""
		frappe = self._frappe
		self._gateway.require_erpnext(ORDER_FROM_QUOTATION_KIND)
		key = self.resolve_operation_key(operation_key)
		quotation_name = _clean_text(supplier_quotation, "supplier_quotation")
		clean_schedule = _clean_date(schedule_date, "schedule_date", required=False)

		quotation = frappe.get_doc(SUPPLIER_QUOTATION_DOCTYPE, quotation_name)
		frappe.has_permission(SUPPLIER_QUOTATION_DOCTYPE, "read", doc=quotation, throw=True)
		self.require_company_access(quotation.company)
		if int(quotation.get("docstatus") or 0) != 1:
			raise BusinessDocumentRequestError(
				frappe._("The supplier quotation must be submitted before converting to a purchase order."),
				reason="source_not_submitted",
			)

		canonical: dict[str, object] = {"supplier_quotation": quotation_name}
		if clean_schedule is not None:
			canonical["schedule_date"] = clean_schedule
		draft_request = DraftRequest(
			kind=ORDER_FROM_QUOTATION_KIND,
			operation_key=key,
			values=canonical,
			module=BRIDGE_MODULE,
			digest=request_digest(ORDER_FROM_QUOTATION_KIND, canonical),
		)
		mapper = frappe.get_attr(QUOTATION_TO_ORDER_MAPPER)

		def build_order():
			mapped = mapper(quotation_name)
			if clean_schedule:
				if not mapped.get("schedule_date"):
					mapped["schedule_date"] = clean_schedule
				for line in mapped.get("items") or []:
					if not line.get("schedule_date"):
						line["schedule_date"] = clean_schedule
			return mapped

		receipt = self._gateway.run_once(draft_request, PURCHASE_ORDER_DOCTYPE, build_order)
		opened = frappe.get_doc(PURCHASE_ORDER_DOCTYPE, receipt.name)
		return {
			"doctype": PURCHASE_ORDER_DOCTYPE,
			"name": receipt.name,
			"company": opened.company,
			"supplier": opened.supplier,
			"source_quotation": quotation_name,
			"total": opened.get("total", 0.0),
			"grand_total": opened.get("grand_total", 0.0),
			"operation_key": receipt.operation_key,
			"replayed": receipt.replayed,
		}

	def create_purchase_invoice_from_order(
		self,
		*,
		purchase_order: str,
		bill_no: str | None = None,
		bill_date: str | None = None,
		posting_date: str | None = None,
		due_date: str | None = None,
		operation_key: str | None = None,
	) -> dict:
		"""CC-P383-B: convert a submitted Purchase Order into one draft Purchase Invoice without stock move."""
		frappe = self._frappe
		self._gateway.require_erpnext(INVOICE_FROM_ORDER_KIND)
		key = self.resolve_operation_key(operation_key)
		order_name = _clean_text(purchase_order, "purchase_order")
		clean_bill_no = _clean_text(bill_no, "bill_no", required=False)
		clean_bill_date = _clean_date(bill_date, "bill_date", required=False)
		clean_posting = _clean_date(posting_date, "posting_date", required=False)
		clean_due = _clean_date(due_date, "due_date", required=False)

		order = frappe.get_doc(PURCHASE_ORDER_DOCTYPE, order_name)
		frappe.has_permission(PURCHASE_ORDER_DOCTYPE, "read", doc=order, throw=True)
		self.require_company_access(order.company)
		if int(order.get("docstatus") or 0) != 1:
			raise BusinessDocumentRequestError(
				frappe._("The purchase order must be submitted before opening a purchase invoice."),
				reason="source_not_submitted",
			)

		canonical: dict[str, object] = {"purchase_order": order_name}
		for field_key, clean_field in (
			("bill_no", clean_bill_no),
			("bill_date", clean_bill_date),
			("posting_date", clean_posting),
			("due_date", clean_due),
		):
			if clean_field is not None:
				canonical[field_key] = clean_field
		draft_request = DraftRequest(
			kind=INVOICE_FROM_ORDER_KIND,
			operation_key=key,
			values=canonical,
			module=BRIDGE_MODULE,
			digest=request_digest(INVOICE_FROM_ORDER_KIND, canonical),
		)
		mapper = frappe.get_attr(ORDER_TO_INVOICE_MAPPER)

		def build_invoice():
			mapped = mapper(order_name)
			# Pin update_stock to 0 so ERPNext posts no Stock Ledger Entry and alters no Bin quantity.
			mapped["update_stock"] = 0
			if clean_bill_no is not None:
				mapped["bill_no"] = clean_bill_no
			if clean_bill_date is not None:
				mapped["bill_date"] = clean_bill_date
			if clean_posting is not None:
				mapped["set_posting_time"] = 1
				mapped["posting_date"] = clean_posting
			if clean_due is not None:
				mapped["due_date"] = clean_due
			return mapped

		receipt = self._gateway.run_once(draft_request, PURCHASE_INVOICE_DOCTYPE, build_invoice)
		opened = frappe.get_doc(PURCHASE_INVOICE_DOCTYPE, receipt.name)
		return {
			"doctype": PURCHASE_INVOICE_DOCTYPE,
			"name": receipt.name,
			"company": opened.company,
			"supplier": opened.supplier,
			"source_order": order_name,
			"update_stock": 0,
			"total": opened.get("total", 0.0),
			"grand_total": opened.get("grand_total", 0.0),
			"operation_key": receipt.operation_key,
			"replayed": receipt.replayed,
		}

	def submit_purchasing_document(self, *, doctype: str, name: str) -> dict:
		"""Submit a draft Supplier Quotation, Purchase Order or non-stock Purchase Invoice."""
		frappe = self._frappe
		clean_doctype = _clean_text(doctype, "doctype")
		clean_name = _clean_text(name, "name")
		self._gateway.require_erpnext(clean_doctype)
		self.require_human_session(frappe._("Only a signed-in human may submit a purchasing document."))
		if clean_doctype not in SUBMITTABLE_PURCHASING_DOCTYPES:
			raise BusinessDocumentRequestError(
				frappe._("Only Supplier Quotation, Purchase Order and Purchase Invoice can be submitted here.")
			)
		document = frappe.get_doc(clean_doctype, clean_name)
		frappe.has_permission(clean_doctype, "read", doc=document, throw=True)
		frappe.has_permission(clean_doctype, "submit", doc=document, throw=True)
		self.require_company_access(document.company)
		if clean_doctype == PURCHASE_INVOICE_DOCTYPE and int(document.get("update_stock") or 0) != 0:
			raise BusinessDocumentRequestError(
				frappe._("Purchase invoices that change stock are outside the purchasing bridge scope.")
			)
		if int(document.get("docstatus") or 0) == 1:
			return {
				"doctype": clean_doctype,
				"name": document.name,
				"company": document.company,
				"docstatus": 1,
				"replayed": True,
			}
		document.submit()
		return {
			"doctype": clean_doctype,
			"name": document.name,
			"company": document.company,
			"docstatus": int(document.get("docstatus") or 1),
			"replayed": False,
		}
