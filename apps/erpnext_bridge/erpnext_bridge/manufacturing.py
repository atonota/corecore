# SPDX-License-Identifier: MIT
"""Complete an ERPNext Work Order with exactly one Manufacture Stock Entry (CC-P686).

ERPNext builds the entry with its own `make_stock_entry` (work_order.py). The bridge compares the
raw material consumption and the finished goods receipt with the Work Order before posting. The
entry and its `ERB Operation` key row are written behind one savepoint: a failed submit leaves no
stock movement, a repeated key returns the first entry, and a Work Order without remaining
quantity refuses a new completion.
"""

from __future__ import annotations

from decimal import Decimal

from platform_core.sdk.business_documents import BusinessDocumentRequestError, DraftRequest, request_digest

from erpnext_bridge.gateway import OPERATION_DOCTYPE, ErpnextDocumentGateway
from erpnext_bridge.purchasing import BRIDGE_MODULE, ErpnextPurchasingService, _clean_decimal, _clean_text

WORK_ORDER_DOCTYPE = "Work Order"
STOCK_ENTRY_DOCTYPE = "Stock Entry"
COMPLETION_KIND = "work_order_completion"
MANUFACTURE = "Manufacture"
MAKE_STOCK_ENTRY = "erpnext.manufacturing.doctype.work_order.work_order.make_stock_entry"
SAVEPOINT = "erb_work_order_completion"
CLOSED_STATUSES = frozenset({"Stopped", "Closed", "Completed", "Cancelled"})
PRECISION = Decimal("0.001")


def _qty(raw: object) -> Decimal:
	return Decimal(str(raw or 0)).quantize(PRECISION)


def compare_with_work_order(order, entry, qty: Decimal) -> dict:
	"""Compare consumed raw materials and received finished goods of `entry` with `order` for `qty`."""
	planned = _qty(order.get("qty"))
	expected: dict[str, Decimal] = {}
	for line in order.get("required_items") or []:
		share = _qty(line.get("required_qty")) * qty / planned
		expected[line.get("item_code")] = expected.get(line.get("item_code"), Decimal(0)) + share
	consumed: dict[str, Decimal] = {}
	finished = Decimal(0)
	for row in entry.get("items") or []:
		moved = _qty(row.get("transfer_qty") if row.get("transfer_qty") is not None else row.get("qty"))
		if row.get("is_finished_item"):
			finished += moved
		elif row.get("s_warehouse") and not row.get("t_warehouse"):
			consumed[row.get("item_code")] = consumed.get(row.get("item_code"), Decimal(0)) + moved
	materials = [
		{
			"item_code": code,
			"expected_qty": str(expected.get(code, Decimal(0)).quantize(PRECISION)),
			"consumed_qty": str(consumed.get(code, Decimal(0)).quantize(PRECISION)),
		}
		for code in sorted(set(expected) | set(consumed))
	]
	return {
		"finished_item": order.get("production_item"),
		"expected_finished_qty": str(qty.quantize(PRECISION)),
		"finished_qty": str(finished.quantize(PRECISION)),
		"materials": materials,
		"matches": finished.quantize(PRECISION) == qty.quantize(PRECISION)
		and all(line["expected_qty"] == line["consumed_qty"] for line in materials),
	}


class WorkOrderCompletionService:
	"""Post one submitted Manufacture Stock Entry per operation key for an ERPNext Work Order."""

	def __init__(self, frappe_module=None, gateway: ErpnextDocumentGateway | None = None):
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)

	def complete_work_order(self, work_order: object, qty: object, operation_key: object = None) -> dict:
		frappe = self._frappe
		name = _clean_text(work_order, "work_order")
		quantity = Decimal(_clean_decimal(qty, "qty", positive=True))
		key = ErpnextPurchasingService(frappe, self._gateway).resolve_operation_key(operation_key)
		values = {"work_order": name, "qty": str(quantity)}
		request = DraftRequest(
			kind=COMPLETION_KIND,
			operation_key=key,
			values=values,
			module=BRIDGE_MODULE,
			digest=request_digest(COMPLETION_KIND, values),
		)
		self._gateway.require_erpnext(COMPLETION_KIND)
		earlier = self._gateway.earlier_receipt(request)
		if earlier is not None:
			return self._reply(name, earlier.name, quantity, key, replayed=True)
		order = frappe.get_doc(WORK_ORDER_DOCTYPE, name, for_update=True)
		frappe.has_permission(WORK_ORDER_DOCTYPE, "read", doc=order, throw=True)
		remaining = _qty(order.get("qty")) - _qty(order.get("produced_qty"))
		if order.get("docstatus") != 1 or order.get("status") in CLOSED_STATUSES or quantity > remaining:
			raise BusinessDocumentRequestError(
				frappe._("Work Order {0} cannot take {1} more finished units. Remaining: {2}.").format(
					name, quantity, remaining
				),
				reason="work_order_not_open",
			)
		frappe.db.savepoint(SAVEPOINT)
		try:
			entry = frappe.get_doc(frappe.get_attr(MAKE_STOCK_ENTRY)(name, MANUFACTURE, float(quantity)))
			if not compare_with_work_order(order, entry, quantity)["matches"]:
				raise BusinessDocumentRequestError(
					frappe._("The stock entry does not match Work Order {0}. Nothing was posted.").format(name),
					reason="work_order_mismatch",
				)
			entry.insert()
			entry.submit()
			operation = frappe.get_doc(
				{
					"doctype": OPERATION_DOCTYPE,
					"operation_key": key,
					"record_kind": COMPLETION_KIND,
					"module": BRIDGE_MODULE,
					"request_digest": request.digest,
					"document_type": STOCK_ENTRY_DOCTYPE,
					"document_name": entry.name,
				}
			)
			# ignore-permissions: internal key row; insert() and submit() above checked the user's rights.
			operation.insert(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions
		except Exception as failure:
			# Nothing of a failed completion stays: no stock entry, no ledger row and no key row.
			frappe.db.rollback(save_point=SAVEPOINT)
			earlier = None
			if isinstance(failure, frappe.DuplicateEntryError):
				earlier = self._gateway.earlier_receipt(request)
			if earlier is None:
				raise
			return self._reply(name, earlier.name, quantity, key, replayed=True)
		return self._reply(name, entry.name, quantity, key, replayed=False)

	def _reply(self, name: str, entry_name: str, quantity: Decimal, key: str, *, replayed: bool) -> dict:
		frappe = self._frappe
		order = frappe.get_doc(WORK_ORDER_DOCTYPE, name)
		entry = frappe.get_doc(STOCK_ENTRY_DOCTYPE, entry_name)
		return {
			"work_order": name,
			"stock_entry": entry_name,
			"operation_key": key,
			"replayed": replayed,
			"comparison": compare_with_work_order(order, entry, quantity),
		}
