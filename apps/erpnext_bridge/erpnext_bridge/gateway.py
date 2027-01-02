# SPDX-License-Identifier: MIT
"""ERPNext gateway of the business document contract (CC-P379).

The contract is `platform_core.sdk.business_documents`. This app maps a checked request to one
ERPNext draft document. It calls ERPNext only through the Frappe document API and copies no
ERPNext code.

One `ERB Operation` row exists per operation key. Its name is the key. The row and the document
are written in the same transaction, behind a savepoint. A repeated key finds the row and returns
the first document. When a parallel request stores the key first, this request's document is
rolled back and the first document wins.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal

from platform_core.sdk.business_documents import (
	CUSTOMER,
	PAYMENT,
	PURCHASE_INVOICE,
	PURCHASE_ORDER,
	QUOTATION,
	SALES_INVOICE,
	SALES_ORDER,
	SUPPLIER,
	BusinessBackendUnavailableError,
	DraftReceipt,
	DraftRequest,
	OperationKeyReusedError,
)

ERPNEXT = "erpnext"
OPERATION_DOCTYPE = "ERB Operation"
SAVEPOINT = "erb_operation"
OPERATION_FIELDS = ["record_kind", "request_digest", "document_type", "document_name"]

DOCTYPES = {
	CUSTOMER: "Customer",
	SUPPLIER: "Supplier",
	QUOTATION: "Quotation",
	SALES_ORDER: "Sales Order",
	PURCHASE_ORDER: "Purchase Order",
	SALES_INVOICE: "Sales Invoice",
	PURCHASE_INVOICE: "Purchase Invoice",
	PAYMENT: "Payment Entry",
}


# ERPNext validates the coupon and applies its pricing rules itself (CC-P702).
SALES_FIELDS = {"company": "company", "currency": "currency", "coupon_code": "coupon_code"}


def _number(text: str) -> float:
	# ERPNext keeps amounts in Float and Currency fields. The contract value stays exact until here.
	return float(Decimal(text))


def _store_operation(frappe, request: DraftRequest, doctype: str, document_name: str) -> None:
	"""Record a successfully authorized document in the caller's transaction."""
	operation = frappe.get_doc(
		{
			"doctype": OPERATION_DOCTYPE,
			"operation_key": request.operation_key,
			"record_kind": request.kind,
			"module": request.module,
			"request_digest": request.digest,
			"document_type": doctype,
			"document_name": document_name,
		}
	)
	# ignore-permissions: internal operation key only. The caller checked document access before creation.
	operation.insert(  # nosemgrep: frappe-ignore-permissions
		ignore_permissions=True,
	)


class ErpnextValues:
	"""Map canonical contract values to the fields of the ERPNext document."""

	@staticmethod
	def lines(values: dict, **row_fields) -> list[dict]:
		rows = []
		for line in values["items"]:
			row = {"item_code": line["item_code"], "qty": _number(line["qty"]), **row_fields}
			if "rate" in line:
				row["rate"] = _number(line["rate"])
			if "description" in line:
				row["description"] = line["description"]
			rows.append(row)
		return rows

	@staticmethod
	def common(values: dict, names: dict[str, str]) -> dict:
		return {target: values[source] for source, target in names.items() if source in values}

	def build(self, kind: str, values: dict) -> dict:
		builder = getattr(self, kind)
		return builder(values)

	def customer(self, values: dict) -> dict:
		mapped = {"customer_name": values["party_name"]}
		mapped["customer_type"] = "Individual" if values.get("party_type") == "individual" else "Company"
		return mapped | self.common(values, {"tax_id": "tax_id"})

	def supplier(self, values: dict) -> dict:
		return {"supplier_name": values["party_name"]} | self.common(values, {"tax_id": "tax_id"})

	def quotation(self, values: dict) -> dict:
		mapped = {"quotation_to": "Customer", "party_name": values["customer"], "items": self.lines(values)}
		return mapped | self.common(values, SALES_FIELDS | {"valid_until": "valid_till"})

	def sales_order(self, values: dict) -> dict:
		delivery = values["delivery_date"]
		mapped = {
			"customer": values["customer"],
			"delivery_date": delivery,
			"items": self.lines(values, delivery_date=delivery),
		}
		return mapped | self.common(values, SALES_FIELDS)

	def purchase_order(self, values: dict) -> dict:
		schedule = values["schedule_date"]
		mapped = {
			"supplier": values["supplier"],
			"schedule_date": schedule,
			"items": self.lines(values, schedule_date=schedule),
		}
		return mapped | self.common(values, {"company": "company", "currency": "currency"})

	def sales_invoice(self, values: dict) -> dict:
		mapped = {"customer": values["customer"], "items": self.lines(values)}
		return (
			mapped
			| self.invoice_dates(values)
			| self.common(values, SALES_FIELDS | {"remarks": "remarks"})
		)

	def purchase_invoice(self, values: dict) -> dict:
		mapped = {"supplier": values["supplier"], "items": self.lines(values)}
		return (
			mapped
			| self.invoice_dates(values)
			| self.common(
				values,
				{"company": "company", "currency": "currency", "remarks": "remarks", "bill_no": "bill_no"},
			)
		)

	@staticmethod
	def invoice_dates(values: dict) -> dict:
		mapped = {}
		if "posting_date" in values:
			mapped |= {"set_posting_time": 1, "posting_date": values["posting_date"]}
		if "due_date" in values:
			mapped["due_date"] = values["due_date"]
		return mapped

	def payment(self, values: dict) -> dict:
		amount = _number(values["amount"])
		receive = values["direction"] == "receive"
		mapped = {
			"payment_type": "Receive" if receive else "Pay",
			"party_type": "Customer" if values["party_kind"] == CUSTOMER else "Supplier",
			"party": values["party"],
			"paid_amount": amount,
			"received_amount": amount,
			"paid_to" if receive else "paid_from": values["account"],
			"reference_date": values.get("posting_date") or date.today().isoformat(),
		}
		return mapped | self.common(
			values,
			{
				"company": "company",
				"posting_date": "posting_date",
				"reference": "reference_no",
				"remarks": "remarks",
			},
		)


class ErpnextDocumentGateway:
	"""Open one ERPNext draft per operation key. Frappe and the mapper come in through the constructor."""

	def __init__(self, frappe_module=None, values: ErpnextValues | None = None):
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._values = values or ErpnextValues()

	def create_draft(self, request: DraftRequest) -> DraftReceipt:
		"""Open one draft ERPNext document for `request`, or replay the earlier receipt."""
		self.require_erpnext(request.kind)
		doctype = DOCTYPES[request.kind]

		def build_document():
			document = self._frappe.new_doc(doctype)
			document.update(self._values.build(request.kind, dict(request.values)))
			return document

		return self.run_once(request, doctype, build_document)

	def run_once(
		self, request: DraftRequest, doctype: str, build_document: Callable[[], object]
	) -> DraftReceipt:
		"""Insert one draft built by `build_document` per operation key inside a savepoint."""
		frappe = self._frappe
		self.require_erpnext(request.kind)
		earlier = self.earlier_receipt(request)
		if earlier is not None:
			return earlier
		frappe.has_permission(doctype, "create", throw=True)
		frappe.db.savepoint(SAVEPOINT)
		document = build_document()
		# insert() runs ERPNext validation and the user's create permission. It never submits.
		document.insert()
		try:
			_store_operation(frappe, request, doctype, document.name)
		except frappe.DuplicateEntryError:
			# A parallel request stored this key first. Its document wins; this one is undone.
			frappe.db.rollback(save_point=SAVEPOINT)
			earlier = self.earlier_receipt(request)
			if earlier is None:
				raise
			return earlier
		return DraftReceipt(kind=request.kind, name=document.name, operation_key=request.operation_key)

	def require_erpnext(self, kind: str) -> None:
		"""Refuse the call when ERPNext is not installed on the current site."""
		frappe = self._frappe
		if ERPNEXT not in (frappe.get_installed_apps() or []):
			message = frappe._("ERPNext is not installed on this site. The {0} record was not created.")
			raise BusinessBackendUnavailableError(message.format(kind))

	def earlier_receipt(self, request: DraftRequest) -> DraftReceipt | None:
		"""The record an earlier request opened for this key, after a fresh read permission check."""
		frappe = self._frappe
		row = frappe.db.get_value(
			OPERATION_DOCTYPE, request.operation_key, OPERATION_FIELDS, as_dict=True, for_update=True
		)
		if not row:
			return None
		if row.get("record_kind") != request.kind or row.get("request_digest") != request.digest:
			raise OperationKeyReusedError(
				frappe._("This operation key was used with other values. Make a new key and try again.")
			)
		frappe.has_permission(row["document_type"], "read", doc=row["document_name"], throw=True)
		return DraftReceipt(
			kind=request.kind, name=row["document_name"], operation_key=request.operation_key, replayed=True
		)
