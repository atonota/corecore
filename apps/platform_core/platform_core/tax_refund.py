"""Line refund: record the refund of chosen invoice lines once per idempotency key (AJA-1758, CC-P175).

The result follows the TaxResult schema in contracts/tax_result.openapi.json (AJA-1756) with
`operation` "refund". The key rules follow contracts/idempotency.md (AJA-1749), sections 1, 4 and 5.

A refund reads the frozen invoice copy (`invoice`) of a purchase result. It never calculates tax
again, so a later rate change cannot move the refunded amount. Refund amounts are positive.

The ledger keeps the refund records and the accounting entries. One ledger stands for one
institution: a key of another institution lives in another ledger and is unknown here.
`RefundLedger` persists its records in the site database (`PLT Tax Refund`) by default.
`InMemoryRefundStore` exists strictly for isolated unit tests.

Amounts are Decimal and leave as decimal text. A float never takes part.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

INVOICE_DOCTYPE = "PLT Tax Invoice"
REFUND_DOCTYPE = "PLT Tax Refund"
KEY_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
_REFUND_ROW_FIELDS = (
	"idempotency_key",
	"request_digest",
	"invoice_number",
	"line_ids_json",
	"snapshot_json",
)
_ENTRY_ROW_FIELDS = (
	"idempotency_key",
	"invoice_number",
	"refund_number",
	"issued_on",
	"currency",
	"net_amount",
	"tax_amount",
	"gross_amount",
)


class IdempotencyKeyMissingError(ValueError):
	"""The key is missing or is not a lowercase UUID 4 (idempotency.md, section 1)."""


class IdempotencyKeyReusedError(ValueError):
	"""The same key came with other content (idempotency.md, section 5)."""


def _money(amount: Decimal, currency: str) -> dict[str, str]:
	return {"value": f"{amount:.2f}", "currency": currency}


def _total(lines: Sequence[Mapping[str, Any]], field: str) -> Decimal:
	return sum((Decimal(line[field]["value"]) for line in lines), Decimal(0))


def _refund_row_name(idempotency_key: str) -> str:
	return hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()


def _invoice_row_name(invoice_number: str) -> str:
	return hashlib.sha256(invoice_number.encode("utf-8")).hexdigest()


def _read_field(container: Any, field_name: str) -> Any:
	if isinstance(container, Mapping):
		return container.get(field_name)
	return getattr(container, field_name, None)


def _is_duplicate_entry(runtime: Any, error: BaseException) -> bool:
	database = getattr(runtime, "db", None)
	checker = getattr(database, "is_duplicate_entry", None)
	if callable(checker) and checker(error):
		return True
	duplicate_type = getattr(runtime, "DuplicateEntryError", None)
	if (
		isinstance(duplicate_type, type)
		and issubclass(duplicate_type, BaseException)
		and isinstance(error, duplicate_type)
	):
		return True
	return error.__class__.__name__ == "DuplicateEntryError"


def _commit_database(runtime: Any) -> None:
	flags = getattr(runtime, "flags", None)
	if any(getattr(flags, flag, False) for flag in _MAINTENANCE_FLAGS):
		return
	commit_fn = getattr(getattr(runtime, "db", None), "commit", None)
	if callable(commit_fn):
		commit_fn()


class RefundStore(Protocol):
	"""Persistence port for tax refund records and accounting entries."""

	def find_by_key(self, idempotency_key: str) -> dict[str, Any] | None: ...

	def refunded_line_ids(self, invoice_number: str) -> set[str]: ...

	def list_entries(self, invoice_number: str | None = None) -> list[dict[str, Any]]: ...

	def all_refunds(self) -> dict[str, dict[str, Any]]: ...

	def save_refund(
		self,
		*,
		idempotency_key: str,
		request_digest: str,
		invoice_number: str,
		refund_number: str,
		issued_on: str,
		currency: str,
		line_ids: Sequence[str],
		totals: Mapping[str, Mapping[str, str]],
		refund_payload: Mapping[str, Any],
	) -> dict[str, Any]: ...


class InMemoryRefundStore:
	"""In-memory refund ledger store strictly for unit tests."""

	def __init__(self) -> None:
		self._refunds: dict[str, dict[str, Any]] = {}
		self._entries: list[dict[str, Any]] = []
		self._lock = threading.RLock()

	def find_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
		with self._lock:
			found = self._refunds.get(idempotency_key)
			return copy.deepcopy(found) if found is not None else None

	def refunded_line_ids(self, invoice_number: str) -> set[str]:
		with self._lock:
			return {
				line_id
				for record in self._refunds.values()
				if record["invoice_number"] == invoice_number
				for line_id in record["line_ids"]
			}

	def list_entries(self, invoice_number: str | None = None) -> list[dict[str, Any]]:
		with self._lock:
			return [
				copy.deepcopy(entry)
				for entry in self._entries
				if invoice_number is None or entry["invoice_number"] == invoice_number
			]

	def all_refunds(self) -> dict[str, dict[str, Any]]:
		with self._lock:
			return copy.deepcopy(self._refunds)

	def save_refund(
		self,
		*,
		idempotency_key: str,
		request_digest: str,
		invoice_number: str,
		refund_number: str,
		issued_on: str,
		currency: str,
		line_ids: Sequence[str],
		totals: Mapping[str, Mapping[str, str]],
		refund_payload: Mapping[str, Any],
	) -> dict[str, Any]:
		del currency
		with self._lock:
			known = self._refunds.get(idempotency_key)
			if known is not None:
				if known["digest"] != request_digest:
					raise IdempotencyKeyReusedError("this idempotency key was used for another refund")
				return copy.deepcopy(known["result"])
			taken = self.refunded_line_ids(invoice_number).intersection(line_ids)
			if taken:
				raise ValueError(f"lines are already refunded: {sorted(taken)}")
			copied_payload = copy.deepcopy(dict(refund_payload))
			copied_totals = copy.deepcopy(dict(totals))
			self._refunds[idempotency_key] = {
				"digest": request_digest,
				"invoice_number": invoice_number,
				"line_ids": tuple(line_ids),
				"result": copy.deepcopy(copied_payload),
			}
			self._entries.append(
				{
					"entry_type": "refund",
					"idempotency_key": idempotency_key,
					"invoice_number": invoice_number,
					"refund_number": refund_number,
					"issued_on": issued_on,
					**copied_totals,
				}
			)
			return copied_payload


def _decode_refund_row(stored_row: Any) -> dict[str, Any]:
	raw_lines = str(_read_field(stored_row, "line_ids_json") or "[]")
	raw_snapshot = str(_read_field(stored_row, "snapshot_json") or "{}")
	return {
		"digest": str(_read_field(stored_row, "request_digest") or ""),
		"invoice_number": str(_read_field(stored_row, "invoice_number") or ""),
		"line_ids": tuple(json.loads(raw_lines)),
		"result": json.loads(raw_snapshot),
	}


def _entry_from_row(stored_row: Any) -> dict[str, Any]:
	currency = str(_read_field(stored_row, "currency") or "")
	return {
		"entry_type": "refund",
		"idempotency_key": str(_read_field(stored_row, "idempotency_key") or ""),
		"invoice_number": str(_read_field(stored_row, "invoice_number") or ""),
		"refund_number": str(_read_field(stored_row, "refund_number") or ""),
		"issued_on": str(_read_field(stored_row, "issued_on") or ""),
		"net": {"value": str(_read_field(stored_row, "net_amount") or "0.00"), "currency": currency},
		"tax": {"value": str(_read_field(stored_row, "tax_amount") or "0.00"), "currency": currency},
		"gross": {"value": str(_read_field(stored_row, "gross_amount") or "0.00"), "currency": currency},
	}


class DatabaseRefundStore:
	"""Site-database store writing immutable `PLT Tax Refund` records."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime
		self._lock = threading.RLock()

	def _active_runtime(self) -> Any:
		if self._runtime is not None:
			active = self._runtime
		else:
			try:
				import frappe as active
			except ModuleNotFoundError as exc:
				raise RuntimeError(
					"DatabaseRefundStore requires an active Frappe site database."
				) from exc
		database = getattr(active, "db", None)
		if (
			database is None
			or not callable(getattr(database, "get_value", None))
			or not callable(getattr(database, "get_all", None))
			or not callable(getattr(active, "get_doc", None))
		):
			raise RuntimeError("DatabaseRefundStore requires an active Frappe site database.")
		return active

	@staticmethod
	def _lock_invoice_row(active: Any, invoice_number: str) -> None:
		try:
			active.db.get_value(
				INVOICE_DOCTYPE,
				_invoice_row_name(invoice_number),
				"name",
				for_update=True,
			)
		except TypeError:
			active.db.get_value(INVOICE_DOCTYPE, _invoice_row_name(invoice_number), "name")

	def find_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
		active = self._active_runtime()
		stored_row = active.db.get_value(
			REFUND_DOCTYPE,
			_refund_row_name(idempotency_key),
			list(_REFUND_ROW_FIELDS),
			as_dict=True,
		)
		if not stored_row:
			return None
		return _decode_refund_row(stored_row)

	def refunded_line_ids(self, invoice_number: str) -> set[str]:
		active = self._active_runtime()
		rows = active.db.get_all(
			REFUND_DOCTYPE,
			filters={"invoice_number": invoice_number},
			fields=["line_ids_json"],
			order_by="creation asc",
		)
		collected: set[str] = set()
		for row in rows:
			raw_lines = _read_field(row, "line_ids_json")
			if isinstance(raw_lines, str) and raw_lines:
				collected.update(json.loads(raw_lines))
		return collected

	def list_entries(self, invoice_number: str | None = None) -> list[dict[str, Any]]:
		active = self._active_runtime()
		query_filters = {"invoice_number": invoice_number} if invoice_number is not None else None
		rows = active.db.get_all(
			REFUND_DOCTYPE,
			filters=query_filters,
			fields=list(_ENTRY_ROW_FIELDS),
			order_by="creation asc",
		)
		return [_entry_from_row(row) for row in rows]

	def all_refunds(self) -> dict[str, dict[str, Any]]:
		active = self._active_runtime()
		rows = active.db.get_all(
			REFUND_DOCTYPE,
			fields=list(_REFUND_ROW_FIELDS),
			order_by="creation asc",
		)
		return {
			str(_read_field(row, "idempotency_key")): _decode_refund_row(row)
			for row in rows
			if _read_field(row, "idempotency_key")
		}

	def save_refund(
		self,
		*,
		idempotency_key: str,
		request_digest: str,
		invoice_number: str,
		refund_number: str,
		issued_on: str,
		currency: str,
		line_ids: Sequence[str],
		totals: Mapping[str, Mapping[str, str]],
		refund_payload: Mapping[str, Any],
	) -> dict[str, Any]:
		with self._lock:
			active = self._active_runtime()
			self._lock_invoice_row(active, invoice_number)
			known = self.find_by_key(idempotency_key)
			if known is not None:
				if known["digest"] != request_digest:
					raise IdempotencyKeyReusedError("this idempotency key was used for another refund")
				return copy.deepcopy(known["result"])
			taken = self.refunded_line_ids(invoice_number).intersection(line_ids)
			if taken:
				raise ValueError(f"lines are already refunded: {sorted(taken)}")
			row_name = _refund_row_name(idempotency_key)
			snapshot_text = json.dumps(refund_payload, sort_keys=True, ensure_ascii=False)
			line_ids_text = json.dumps(list(line_ids), ensure_ascii=False)
			document = active.get_doc(
				{
					"doctype": REFUND_DOCTYPE,
					"name": row_name,
					"idempotency_key": idempotency_key,
					"request_digest": request_digest,
					"invoice_number": invoice_number,
					"refund_number": refund_number,
					"issued_on": issued_on,
					"currency": currency,
					"net_amount": totals["net"]["value"],
					"tax_amount": totals["tax"]["value"],
					"gross_amount": totals["gross"]["value"],
					"line_ids_json": line_ids_text,
					"snapshot_json": snapshot_text,
				}
			)
			try:
				document.db_insert()
			except Exception as error:
				if not _is_duplicate_entry(active, error):
					raise
				winner = self.find_by_key(idempotency_key)
				if winner is None:
					raise
				if winner["digest"] != request_digest:
					raise IdempotencyKeyReusedError(
						"this idempotency key was used for another refund"
					) from None
				return copy.deepcopy(winner["result"])
			_commit_database(active)
			return copy.deepcopy(dict(refund_payload))


class RefundLedger:
	"""Refund records by idempotency key, plus one accounting entry per recorded refund."""

	def __init__(self, store: RefundStore | None = None) -> None:
		if store is not None and not all(
			callable(getattr(store, method_name, None))
			for method_name in (
				"find_by_key",
				"refunded_line_ids",
				"list_entries",
				"all_refunds",
				"save_refund",
			)
		):
			raise TypeError("RefundLedger requires a valid RefundStore.")
		self._store: RefundStore = DatabaseRefundStore() if store is None else store
		# Guards the check and the write of one refund inside this process.
		self.lock = threading.RLock()

	@property
	def refunds(self) -> dict[str, dict[str, Any]]:
		return self._store.all_refunds()

	@property
	def entries(self) -> list[dict[str, Any]]:
		return self._store.list_entries()

	def find_refund(self, idempotency_key: str) -> dict[str, Any] | None:
		return self._store.find_by_key(idempotency_key)

	def refunded_line_ids(self, invoice_number: str) -> set[str]:
		return self._store.refunded_line_ids(invoice_number)

	def refunded_gross(self, invoice_number: str) -> str:
		"""Sum of the accounting entries for this invoice, as decimal text."""
		total = sum(
			(
				Decimal(entry["gross"]["value"])
				for entry in self._store.list_entries(invoice_number=invoice_number)
			),
			Decimal(0),
		)
		return f"{total:.2f}"

	def remaining_gross(self, purchase: Mapping[str, Any]) -> str:
		"""Invoice gross minus every recorded refund, as decimal text."""
		invoice = purchase["invoice"]
		left = Decimal(invoice["totals"]["gross"]["value"]) - Decimal(
			self.refunded_gross(invoice["invoice_number"])
		)
		return f"{left:.2f}"

	def record_refund(
		self,
		*,
		idempotency_key: str,
		request_digest: str,
		invoice_number: str,
		refund_number: str,
		issued_on: str,
		currency: str,
		line_ids: Sequence[str],
		totals: Mapping[str, Mapping[str, str]],
		refund_payload: Mapping[str, Any],
	) -> dict[str, Any]:
		return self._store.save_refund(
			idempotency_key=idempotency_key,
			request_digest=request_digest,
			invoice_number=invoice_number,
			refund_number=refund_number,
			issued_on=issued_on,
			currency=currency,
			line_ids=line_ids,
			totals=totals,
			refund_payload=refund_payload,
		)


def refund(
	purchase: Mapping[str, Any],
	line_ids: Sequence[str],
	*,
	idempotency_key: str | None,
	ledger: RefundLedger | None = None,
	refund_number: str,
	issued_on: str,
) -> dict[str, Any]:
	"""Refund the given lines of an invoiced purchase. The same key records the refund once.

	The same key with the same invoice and lines returns the first result and writes nothing.
	`refund_number` and `issued_on` name the refund document; a repeat keeps the first ones.
	"""
	if not isinstance(idempotency_key, str) or not KEY_PATTERN.fullmatch(idempotency_key):
		raise IdempotencyKeyMissingError("idempotency key must be a lowercase UUID 4")
	invoice = purchase.get("invoice")
	if purchase.get("operation") != "purchase" or invoice is None:
		raise ValueError("only an invoiced purchase can be refunded")
	# A string is a sequence of letters. "AB" must not read as lines A and B.
	if isinstance(line_ids, (str, bytes, bytearray)) or not isinstance(line_ids, Sequence):
		raise ValueError("line_ids must be a list of line ids")
	if not all(isinstance(line_id, str) for line_id in line_ids):
		raise ValueError("each line id must be a string")
	wanted = list(line_ids)
	if not wanted:
		raise ValueError("a refund needs at least one line")
	if len(set(wanted)) != len(wanted):
		raise ValueError("a line is listed twice")

	active_ledger = RefundLedger() if ledger is None else ledger
	invoice_number = invoice["invoice_number"]
	content = json.dumps({"invoice_number": invoice_number, "line_ids": sorted(wanted)}, sort_keys=True)
	digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
	# One request at a time: the key check, the line check and both writes are one step.
	# Two requests that arrive together would otherwise both pass the checks and both write.
	with active_ledger.lock:
		known = active_ledger.find_refund(idempotency_key)
		if known is not None:
			if known["digest"] != digest:
				raise IdempotencyKeyReusedError("this idempotency key was used for another refund")
			return copy.deepcopy(known["result"])

		if not (refund_number or "").strip():
			raise ValueError("a refund needs a document number")
		if not DATE_PATTERN.fullmatch(issued_on or ""):
			raise ValueError("issued_on must be a YYYY-MM-DD date")
		date.fromisoformat(issued_on)
		invoice_ids = [line["line_id"] for line in invoice["lines"]]
		if len(set(invoice_ids)) != len(invoice_ids):
			raise ValueError("the invoice repeats a line id, so a line id is not a single line")
		by_id = {line["line_id"]: line for line in invoice["lines"]}
		unknown = [line_id for line_id in wanted if line_id not in by_id]
		if unknown:
			raise ValueError(f"lines are not on the invoice: {unknown}")
		taken = active_ledger.refunded_line_ids(invoice_number).intersection(wanted)
		if taken:
			raise ValueError(f"lines are already refunded: {sorted(taken)}")

		currency = invoice["currency"]
		# Keep the invoice order. The contract lets no line with unknown tax onto an invoice.
		lines = [copy.deepcopy(line) for line in invoice["lines"] if line["line_id"] in wanted]
		net, tax = _total(lines, "net"), _total(lines, "tax")
		totals = {
			"net": _money(net, currency),
			"tax": _money(tax, currency),
			"gross": _money(net + tax, currency),
		}
		cleaned_refund_number = refund_number.strip()
		refund_result = {
			"operation": "refund",
			"idempotency_key": idempotency_key,
			"billing_country": purchase["billing_country"],
			"currency": currency,
			"lines": lines,
			"totals": totals,
			"invoice": {
				"invoice_number": cleaned_refund_number,
				"issued_on": issued_on,
				"currency": currency,
				"lines": copy.deepcopy(lines),
				"totals": copy.deepcopy(totals),
			},
		}
		return active_ledger.record_refund(
			idempotency_key=idempotency_key,
			request_digest=digest,
			invoice_number=invoice_number,
			refund_number=cleaned_refund_number,
			issued_on=issued_on,
			currency=currency,
			line_ids=wanted,
			totals=totals,
			refund_payload=refund_result,
		)
