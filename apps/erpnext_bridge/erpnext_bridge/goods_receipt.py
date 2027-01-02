# SPDX-License-Identifier: MIT
"""ERPNext 16 Purchase Receipt adapter for partial goods receipt (CC-P691 / HYB-LOG02).

Inspects ERPNext 16.64.1 (`3eb2a9435466b6b12667f37d0ef8318ba4f0ca35`):
- Uses built-in `erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt`
  and `PurchaseReceipt.insert()` / `PurchaseReceipt.submit()` so ERPNext remains the single writer
  of `Purchase Receipt`, `Purchase Order Item.received_qty` and `Stock Ledger Entry`.
- Requires site profile `trl_erpnext_profile == "logistics"` (CC-P381 / CC-P684), compatible
  Frappe and ERPNext version-16 ranges, and accepted licences; refuses trial verification on
  production sites.
- Closes the three gaps ERPNext leaves open for partial delivery notifications:
  1. `make_purchase_receipt` maps the full pending quantity of every open line; this adapter keeps
     only delivered lines and aligns `qty`, `received_qty`, `stock_qty` and `warehouse`.
  2. Duplicate delivery notifications with the same operation key replay the first receipt through
     `ERB Operation` without opening or submitting a second `Purchase Receipt`.
  3. Target warehouse existence, non-group leaf status and `Warehouse.company == PurchaseOrder.company`
     are verified upfront before any draft or stock entry is created.
"""

from __future__ import annotations

import json
import operator
import re
from decimal import Decimal

from platform_core.sdk import SDK_VERSION
from platform_core.sdk.business_documents import (
	OPERATION_KEY,
	BusinessDocumentRequestError,
	DraftRequest,
)
from platform_core.sdk.capabilities import parse_range
from platform_core.sdk.goods_receipt import (
	PARTIAL_RECEIPT_KIND,
	GoodsReceipt,
	GoodsReceiptNotice,
	GoodsReceiptService,
	OverReceiptQuantityError,
	ReceivedLine,
	WrongCompanyWarehouseError,
)

from erpnext_bridge.gateway import ErpnextDocumentGateway

BRIDGE_MODULE = "erpnext_bridge"
COMPANY_DOCTYPE = "Company"
WAREHOUSE_DOCTYPE = "Warehouse"
PURCHASE_ORDER_DOCTYPE = "Purchase Order"
PURCHASE_RECEIPT_DOCTYPE = "Purchase Receipt"
ORDER_TO_RECEIPT_MAPPER = "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt"

LOGISTICS_PROFILE = "logistics"
PROFILE_CONF_KEY = "trl_erpnext_profile"
ERP_RANGE = ">=16.0.0,<17.0.0"
SDK_RANGE = ">=1.0.0,<2.0.0"
TRIAL_ENVIRONMENTS = frozenset({"trial", "test", "development"})
ACCEPTED_LICENSES = {
	"frappe": frozenset({"mit"}),
	"erpnext": frozenset({"gnu general public license (v3)", "gpl-3.0", "gpl-3.0-only", "gpl-3.0-or-later"}),
	"erpnext_bridge": frozenset({"mit"}),
}
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_OPERATORS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}

SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["items"],
	"properties": {
		"items": {
			"type": "array",
			"items": {
				"type": "object",
				"additionalProperties": False,
				"required": ["item_code", "qty"],
				"properties": {
					"item_code": {"type": "string", "maxLength": 140},
					"qty": {"type": "string", "maxLength": 40},
				},
			},
		}
	},
}


class IncompatibleLogisticsProfileError(BusinessDocumentRequestError):
	"""The site profile, upstream version or licence does not allow logistics Purchase Receipts."""

	reason = "incompatible_logistics_profile"


class ProductionTrialRefusedError(PermissionError):
	"""The isolated `log02` trial profile check was invoked on a production site."""


def _in_range(version: str | None, spec: str) -> bool:
	if not isinstance(version, str) or not _RELEASE.fullmatch(version.strip()):
		return False
	parsed = tuple(int(piece) for piece in version.strip().split("."))
	return all(_OPERATORS[sign](parsed, bound) for sign, bound in parse_range(spec))


def _format_decimal(num: Decimal) -> str:
	normalized = num.normalize()
	text = format(normalized, "f")
	return text.rstrip("0").rstrip(".") if "." in text else text


def verify_log02_profile(frappe_module=None, *, require_compatible: bool = False) -> dict[str, object]:
	"""Verify Frappe/ERPNext version-16 ranges, licences and the `logistics` site profile."""
	if frappe_module is None:
		import frappe as frappe_module
	site_conf = getattr(frappe_module, "conf", None) or {}
	profile_name = site_conf.get(PROFILE_CONF_KEY) if hasattr(site_conf, "get") else None

	def read_ver(app: str) -> str | None:
		try:
			found = frappe_module.get_attr(f"{app}.__version__")
		except (ImportError, AttributeError, LookupError):
			return None
		return found if isinstance(found, str) else None

	def read_lic(app: str) -> str | None:
		try:
			rows = frappe_module.get_hooks("app_license", app_name=app) or []
		except (ImportError, AttributeError, LookupError):
			return None
		return rows[-1] if rows and isinstance(rows[-1], str) else None

	frappe_ver, erp_ver = read_ver("frappe"), read_ver("erpnext")
	frappe_lic, erp_lic, bridge_lic = read_lic("frappe"), read_lic("erpnext"), read_lic("erpnext_bridge")
	lic_ok = all(
		isinstance(found, str) and found.strip().lower() in ACCEPTED_LICENSES[app]
		for app, found in (("frappe", frappe_lic), ("erpnext", erp_lic), ("erpnext_bridge", bridge_lic))
	)
	ver_ok = _in_range(frappe_ver, ERP_RANGE) and _in_range(erp_ver, ERP_RANGE) and _in_range(SDK_VERSION, SDK_RANGE)
	profile_ok = profile_name == LOGISTICS_PROFILE
	compatible = ver_ok and lic_ok and profile_ok
	report: dict[str, object] = {
		"profile": profile_name,
		"frappe_version": frappe_ver,
		"erpnext_version": erp_ver,
		"erpnext_range": ERP_RANGE,
		"sdk_version": SDK_VERSION,
		"sdk_range": SDK_RANGE,
		"erpnext_license": erp_lic,
		"compatible": compatible,
	}
	if require_compatible and not compatible:
		raise IncompatibleLogisticsProfileError(
			frappe_module._("Logistics purchase receipts require an active ERPNext 16 logistics profile.")
		)
	return report


def ensure_log02_trial_profile(frappe_module=None) -> dict[str, object]:
	"""Verify the isolated `log02` trial environment and refuse execution on production sites."""
	if frappe_module is None:
		import frappe as frappe_module
	flags = getattr(frappe_module, "flags", None)
	site_conf = getattr(frappe_module, "conf", None) or {}
	env_name = str(site_conf.get("site_environment") or "").strip().lower() if hasattr(site_conf, "get") else ""
	if not bool(getattr(flags, "in_test", False)) and env_name not in TRIAL_ENVIRONMENTS:
		raise ProductionTrialRefusedError("The log02 trial profile cannot be enabled on a production site.")
	return verify_log02_profile(frappe_module, require_compatible=True)


class ErpnextGoodsReceiptGateway:
	"""ERPNext 16 adapter implementing `GoodsReceiptPort` with idempotent partial stock receipt."""

	def __init__(self, frappe_module=None, gateway: ErpnextDocumentGateway | None = None) -> None:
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
				"Every goods receipt write needs an operation key: a lowercase UUID 4.",
				reason="operation_key_missing",
			)
		return candidate.strip()

	def _require_permitted_caller(self) -> None:
		frappe = self._frappe
		local_ctx = getattr(frappe, "local", None)
		session_user = getattr(getattr(frappe, "session", None), "user", None)
		if (
			not isinstance(session_user, str)
			or session_user in ("", "Guest")
			or bool(getattr(local_ctx, "yz_agent", None))
			or bool(getattr(local_ctx, "mcp_oauth", None))
			or bool(getattr(local_ctx, "yz_agent_scope", None))
		):
			raise frappe.PermissionError(frappe._("You do not have permission to record a purchase receipt."))

	def record_partial_receipt(self, notice: GoodsReceiptNotice) -> GoodsReceipt:
		"""Create and submit at most one partial `Purchase Receipt` for `notice`."""
		frappe = self._frappe
		self._gateway.require_erpnext(PARTIAL_RECEIPT_KIND)
		self._require_permitted_caller()
		verify_log02_profile(frappe, require_compatible=True)

		order = frappe.get_doc(PURCHASE_ORDER_DOCTYPE, notice.purchase_order)
		frappe.has_permission(PURCHASE_ORDER_DOCTYPE, "read", doc=order, throw=True)
		frappe.has_permission(COMPANY_DOCTYPE, "read", doc=order.company, throw=True)

		draft_request = DraftRequest(
			kind=PARTIAL_RECEIPT_KIND,
			operation_key=notice.operation_key,
			values={"purchase_order": notice.purchase_order, "warehouse": notice.warehouse},
			module=BRIDGE_MODULE,
			digest=notice.digest,
		)
		earlier = self._gateway.earlier_receipt(draft_request)
		if earlier is not None:
			existing = frappe.get_doc(PURCHASE_RECEIPT_DOCTYPE, earlier.name)
			return self._summarize(existing, order, notice, replayed=True)

		frappe.has_permission(PURCHASE_RECEIPT_DOCTYPE, "create", throw=True)
		frappe.has_permission(PURCHASE_RECEIPT_DOCTYPE, "submit", throw=True)
		if int(order.get("docstatus") or 0) != 1:
			raise BusinessDocumentRequestError(
				frappe._("The purchase order must be submitted before recording a purchase receipt."),
				reason="source_not_submitted",
			)
		self._verify_company_warehouse(notice.warehouse, order.company)
		frappe.has_permission(WAREHOUSE_DOCTYPE, "read", doc=notice.warehouse, throw=True)
		matched_targets = self._match_order_lines(order, notice)
		mapper = frappe.get_attr(ORDER_TO_RECEIPT_MAPPER)

		def build_receipt():
			mapped = mapper(order.name)
			mapped["set_warehouse"] = notice.warehouse
			if notice.posting_date is not None:
				mapped["set_posting_time"] = 1
				mapped["posting_date"] = notice.posting_date
			if notice.supplier_delivery_note is not None:
				mapped["supplier_delivery_note"] = notice.supplier_delivery_note
			selected_rows = []
			for mapped_row in mapped.get("items") or []:
				po_row_name = mapped_row.get("purchase_order_item")
				if po_row_name in matched_targets:
					delivered = matched_targets[po_row_name]
					factor = Decimal(str(mapped_row.get("conversion_factor") or 1))
					delivered_float = float(delivered)
					stock_float = float(delivered * factor)
					mapped_row["qty"] = delivered_float
					mapped_row["received_qty"] = delivered_float
					mapped_row["rejected_qty"] = 0.0
					mapped_row["stock_qty"] = stock_float
					mapped_row["received_stock_qty"] = stock_float
					mapped_row["warehouse"] = notice.warehouse
					selected_rows.append(mapped_row)
			if len(selected_rows) != len(matched_targets):
				raise OverReceiptQuantityError(
					frappe._("Requested items are no longer open for receipt on this purchase order.")
				)
			mapped["items"] = selected_rows
			return mapped

		draft = self._gateway.run_once(draft_request, PURCHASE_RECEIPT_DOCTYPE, build_receipt)
		opened = frappe.get_doc(PURCHASE_RECEIPT_DOCTYPE, draft.name)
		if not draft.replayed and int(opened.get("docstatus") or 0) == 0:
			frappe.has_permission(PURCHASE_RECEIPT_DOCTYPE, "submit", doc=opened, throw=True)
			opened.submit()
		refreshed_order = frappe.get_doc(PURCHASE_ORDER_DOCTYPE, order.name)
		return self._summarize(opened, refreshed_order, notice, replayed=draft.replayed)

	def _verify_company_warehouse(self, warehouse_name: str, company_name: str) -> None:
		frappe = self._frappe
		wh_row = frappe.db.get_value(
			WAREHOUSE_DOCTYPE, warehouse_name, ["company", "is_group", "disabled"], as_dict=True
		)
		if (
			not wh_row
			or wh_row.get("company") != company_name
			or int(wh_row.get("is_group") or 0) != 0
			or int(wh_row.get("disabled") or 0) != 0
		):
			raise WrongCompanyWarehouseError(
				frappe._("The target warehouse does not belong to the purchase order company.")
			)

	def _match_order_lines(self, order, notice: GoodsReceiptNotice) -> dict[str, Decimal]:
		frappe = self._frappe
		order_rows = list(order.get("items") or [])
		by_name = {str(row.get("name")): row for row in order_rows if row.get("name")}
		matched: dict[str, Decimal] = {}
		for req_line in notice.items:
			if req_line.purchase_order_item:
				po_row = by_name.get(req_line.purchase_order_item)
				if not po_row or po_row.get("item_code") != req_line.item_code:
					raise BusinessDocumentRequestError("Purchase Order line does not match the requested item.")
			else:
				candidates = [row for row in order_rows if row.get("item_code") == req_line.item_code]
				if len(candidates) != 1:
					raise BusinessDocumentRequestError("Specify purchase_order_item for missing or repeated items.")
				po_row = candidates[0]
			ordered = Decimal(str(po_row.get("qty") or 0))
			already_received = Decimal(str(po_row.get("received_qty") or 0))
			remaining = ordered - already_received
			if req_line.qty > remaining:
				raise OverReceiptQuantityError(
					frappe._("Delivered quantity exceeds the remaining open quantity on the purchase order.")
				)
			matched[str(po_row["name"])] = req_line.qty
		return matched

	@staticmethod
	def _summarize(receipt_doc, order_doc, notice: GoodsReceiptNotice, *, replayed: bool) -> GoodsReceipt:
		po_by_name = {str(row.get("name")): row for row in (order_doc.get("items") or [])}
		summaries = []
		for rec_line in receipt_doc.get("items") or []:
			po_row = po_by_name.get(str(rec_line.get("purchase_order_item")), {})
			ordered = Decimal(str(po_row.get("qty") or rec_line.get("qty") or 0))
			received_total = Decimal(str(po_row.get("received_qty") or rec_line.get("qty") or 0))
			delivered = Decimal(str(rec_line.get("qty") or 0))
			remaining = max(Decimal("0"), ordered - received_total)
			summaries.append(
				ReceivedLine(
					item_code=str(rec_line["item_code"]),
					delivered_qty=_format_decimal(delivered),
					ordered_qty=_format_decimal(ordered),
					received_qty=_format_decimal(received_total),
					remaining_qty=_format_decimal(remaining),
					warehouse=str(rec_line.get("warehouse") or notice.warehouse),
				)
			)
		return GoodsReceipt(
			name=str(receipt_doc["name"]),
			purchase_order=notice.purchase_order,
			company=str(receipt_doc["company"]),
			warehouse=notice.warehouse,
			operation_key=notice.operation_key,
			items=tuple(summaries),
			replayed=replayed,
		)


def record_partial_receipt_for_site(
	*,
	purchase_order: str,
	warehouse: str,
	items: object,
	posting_date: str | None = None,
	supplier_delivery_note: str | None = None,
	operation_key: str | None = None,
	frappe_module=None,
) -> dict[str, object]:
	"""Validate and record one partial Purchase Receipt on the current ERPNext site."""
	if frappe_module is None:
		import frappe as frappe_module
	adapter = ErpnextGoodsReceiptGateway(frappe_module=frappe_module)
	resolved_key = adapter.resolve_operation_key(operation_key)
	parsed_items = frappe_module.parse_json(items) if isinstance(items, str) else items
	outcome = GoodsReceiptService(adapter).record_partial_receipt(
		operation_key=resolved_key,
		purchase_order=purchase_order,
		warehouse=warehouse,
		items=parsed_items,
		posting_date=posting_date,
		supplier_delivery_note=supplier_delivery_note,
	)
	return outcome.as_dict()


def suggest_partial_purchase_receipt(
	purchase_order: str,
	delivery_note_text: str,
	route: str = "structured",
	*,
	frappe_module=None,
) -> dict[str, object]:
	"""Propose partial receipt lines from a delivery note through the model gateway without writing."""
	if frappe_module is None:
		import frappe as frappe_module
	from platform_core.model_gateway import api as model_api

	order = frappe_module.get_doc(PURCHASE_ORDER_DOCTYPE, purchase_order)
	frappe_module.has_permission(PURCHASE_ORDER_DOCTYPE, "read", doc=order, throw=True)
	frappe_module.has_permission(COMPANY_DOCTYPE, "read", doc=order.company, throw=True)
	open_by_code: dict[str, Decimal] = {}
	for row in order.get("items") or []:
		rem = Decimal(str(row.get("qty") or 0)) - Decimal(str(row.get("received_qty") or 0))
		if rem > 0:
			code = str(row["item_code"])
			open_by_code[code] = open_by_code.get(code, Decimal("0")) + rem
	messages = [
		{"role": "system", "content": "Extract delivered item_code and decimal text qty from the delivery note."},
		{
			"role": "user",
			"content": json.dumps(
				{
					"open_items": {code: _format_decimal(qty) for code, qty in open_by_code.items()},
					"delivery_note": str(delivery_note_text or "")[:1000],
				}
			),
		},
	]
	answer = json.loads(model_api.complete(route, messages, schema=SUGGESTION_SCHEMA, limit=512)["text"])
	checked = []
	for line in answer.get("items") or []:
		code = str(line.get("item_code") or "").strip()
		qty = Decimal(str(line.get("qty") or "0"))
		if code not in open_by_code or qty <= 0 or qty > open_by_code[code]:
			raise BusinessDocumentRequestError("Suggested receipt line does not match open purchase order items.")
		checked.append({"item_code": code, "qty": _format_decimal(qty)})
	return {
		"purchase_order": str(order["name"]),
		"company": str(order["company"]),
		"site": getattr(getattr(frappe_module, "local", None), "site", None),
		"items": checked,
		"needs_human_approval": True,
	}
