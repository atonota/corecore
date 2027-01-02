# SPDX-License-Identifier: MIT
"""Open SDK domain port for partial goods receipt against a Purchase Order (CC-P691 / HYB-LOG02).

A module records a partial delivery notification through `GoodsReceiptService`. The core knows only
this pure contract and imports no business application, database driver, network client or model
provider. When `erpnext_bridge` is installed on the site, it binds `goods_receipt_gateway` in its
`hooks.py` to `ErpnextGoodsReceiptGateway`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Protocol

from platform_core.sdk.business_documents import (
	MAX_LINES,
	MAX_TEXT,
	OPERATION_KEY,
	BusinessBackendUnavailableError,
	BusinessDocumentRequestError,
	request_digest,
	resolve_gateway,
)

GOODS_RECEIPT_GATEWAY_HOOK = "goods_receipt_gateway"
PARTIAL_RECEIPT_KIND = "partial_purchase_receipt"
RECEIPT_LINE_FIELDS = frozenset({"item_code", "qty", "purchase_order_item"})


class WrongCompanyWarehouseError(BusinessDocumentRequestError):
	"""The target warehouse is missing, closed, a group node, or belongs to another company."""

	reason = "wrong_company_warehouse"


class OverReceiptQuantityError(BusinessDocumentRequestError):
	"""The delivered quantity exceeds the remaining open quantity on the Purchase Order."""

	reason = "over_receipt_quantity"


@dataclass(frozen=True, slots=True)
class ReceiptLine:
	"""One checked partial delivery line."""

	item_code: str
	qty: Decimal
	purchase_order_item: str | None = None


@dataclass(frozen=True, slots=True)
class GoodsReceiptNotice:
	"""Checked partial delivery notification sent to a `GoodsReceiptPort`."""

	operation_key: str
	purchase_order: str
	warehouse: str
	items: tuple[ReceiptLine, ...]
	posting_date: str | None
	supplier_delivery_note: str | None
	digest: str


@dataclass(frozen=True, slots=True)
class ReceivedLine:
	"""Posted stock and Purchase Order balance for one received line."""

	item_code: str
	delivered_qty: str
	ordered_qty: str
	received_qty: str
	remaining_qty: str
	warehouse: str

	def as_dict(self) -> dict[str, str]:
		"""Serialize the received line summary into plain JSON fields."""
		return {
			"item_code": self.item_code,
			"delivered_qty": self.delivered_qty,
			"ordered_qty": self.ordered_qty,
			"received_qty": self.received_qty,
			"remaining_qty": self.remaining_qty,
			"warehouse": self.warehouse,
		}


@dataclass(frozen=True, slots=True)
class GoodsReceipt:
	"""Submitted Purchase Receipt summary returned for one operation key."""

	name: str
	purchase_order: str
	company: str
	warehouse: str
	operation_key: str
	items: tuple[ReceivedLine, ...]
	replayed: bool = False

	def as_dict(self) -> dict[str, object]:
		"""Serialize the receipt outcome into a JSON-compatible dictionary."""
		return {
			"doctype": "Purchase Receipt",
			"name": self.name,
			"purchase_order": self.purchase_order,
			"company": self.company,
			"warehouse": self.warehouse,
			"operation_key": self.operation_key,
			"replayed": self.replayed,
			"items": [line.as_dict() for line in self.items],
		}


class GoodsReceiptPort(Protocol):
	"""Domain port implemented by a business application adapter or a test fake."""

	def record_partial_receipt(self, notice: GoodsReceiptNotice) -> GoodsReceipt:
		"""Create and submit at most one Purchase Receipt for `notice`."""
		...


def _required_text(raw: object, label: str) -> str:
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > MAX_TEXT:
		raise BusinessDocumentRequestError(f"The {label} field must be text of 1 to {MAX_TEXT} characters.")
	return raw.strip()


def _optional_text(raw: object, label: str) -> str | None:
	return None if raw is None else _required_text(raw, label)


def _clean_date(raw: object, label: str) -> str | None:
	if raw is None:
		return None
	if not isinstance(raw, str):
		raise BusinessDocumentRequestError(f"The {label} field must be an ISO date such as 2027-01-02.")
	try:
		return date.fromisoformat(raw.strip()).isoformat()
	except ValueError as invalid:
		raise BusinessDocumentRequestError(f"The {label} field must be an ISO date such as 2027-01-02.") from invalid


def _clean_positive_decimal(raw: object) -> Decimal:
	if isinstance(raw, bool) or not isinstance(raw, str | int | Decimal):
		raise BusinessDocumentRequestError("The qty field must be a decimal number written as text.")
	try:
		parsed = Decimal(str(raw).strip())
	except InvalidOperation as invalid:
		raise BusinessDocumentRequestError("The qty field must be a decimal number written as text.") from invalid
	if not parsed.is_finite() or parsed <= 0:
		raise BusinessDocumentRequestError("The qty field must be above zero.")
	return parsed


def _clean_lines(raw_lines: object) -> tuple[tuple[ReceiptLine, ...], list[dict[str, str]]]:
	if not isinstance(raw_lines, list | tuple) or not raw_lines or len(raw_lines) > MAX_LINES:
		raise BusinessDocumentRequestError(f"The items list must hold 1 to {MAX_LINES} lines.")
	lines: list[ReceiptLine] = []
	canonical: list[dict[str, str]] = []
	seen_targets: set[str] = set()
	for entry in raw_lines:
		if not isinstance(entry, Mapping):
			raise BusinessDocumentRequestError("Each receipt line must be an object.")
		unknown = set(entry) - RECEIPT_LINE_FIELDS
		if unknown:
			raise BusinessDocumentRequestError(f"Receipt lines do not accept: {', '.join(sorted(unknown))}.")
		code = _required_text(entry.get("item_code"), "item_code")
		po_row = _optional_text(entry.get("purchase_order_item"), "purchase_order_item")
		qty = _clean_positive_decimal(entry.get("qty"))
		target_key = f"row:{po_row}" if po_row else f"item:{code}"
		if target_key in seen_targets:
			raise BusinessDocumentRequestError("Each Purchase Order line may appear at most once per receipt.")
		seen_targets.add(target_key)
		lines.append(ReceiptLine(item_code=code, qty=qty, purchase_order_item=po_row))
		row_map = {"item_code": code, "qty": str(qty)}
		if po_row is not None:
			row_map["purchase_order_item"] = po_row
		canonical.append(row_map)
	return tuple(lines), canonical


class GoodsReceiptService:
	"""Validate partial receipt notices and forward them to the site's `GoodsReceiptPort`."""

	def __init__(self, port: GoodsReceiptPort | None) -> None:
		self._port = port

	@property
	def available(self) -> bool:
		"""Tell whether a goods receipt adapter is installed on the current site."""
		return self._port is not None

	def record_partial_receipt(
		self,
		*,
		operation_key: str,
		purchase_order: str,
		warehouse: str,
		items: object,
		posting_date: str | None = None,
		supplier_delivery_note: str | None = None,
	) -> GoodsReceipt:
		"""Record one partial delivery against `purchase_order`, or replay an earlier notice."""
		if not isinstance(operation_key, str) or not OPERATION_KEY.fullmatch(operation_key.strip()):
			raise BusinessDocumentRequestError(
				"Every goods receipt write needs an operation key: a lowercase UUID 4.",
				reason="operation_key_missing",
			)
		clean_key = operation_key.strip()
		clean_order = _required_text(purchase_order, "purchase_order")
		clean_warehouse = _required_text(warehouse, "warehouse")
		clean_posting = _clean_date(posting_date, "posting_date")
		clean_note = _optional_text(supplier_delivery_note, "supplier_delivery_note")
		checked_lines, canonical_lines = _clean_lines(items)

		canonical: dict[str, object] = {
			"purchase_order": clean_order,
			"warehouse": clean_warehouse,
			"items": canonical_lines,
		}
		if clean_posting is not None:
			canonical["posting_date"] = clean_posting
		if clean_note is not None:
			canonical["supplier_delivery_note"] = clean_note
		if self._port is None:
			raise BusinessBackendUnavailableError(
				"ERPNext is not installed on this site. The partial_purchase_receipt record was not created."
			)
		notice = GoodsReceiptNotice(
			operation_key=clean_key,
			purchase_order=clean_order,
			warehouse=clean_warehouse,
			items=checked_lines,
			posting_date=clean_posting,
			supplier_delivery_note=clean_note,
			digest=request_digest(PARTIAL_RECEIPT_KIND, canonical),
		)
		return self._port.record_partial_receipt(notice)


def current_goods_receipt() -> GoodsReceiptService:
	"""Build `GoodsReceiptService` from the `goods_receipt_gateway` hook of the current site."""
	import frappe

	return GoodsReceiptService(resolve_gateway(frappe.get_hooks(GOODS_RECEIPT_GATEWAY_HOOK) or [], frappe.get_attr))
