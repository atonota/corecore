"""Purchase with a frozen invoice copy, and reading old invoices (AJA-1759, CC-P175).

A purchase finishes only when every line has a known tax. When the tax service is down or the
tax cannot be worked out, the purchase stops with `PurchaseBlockedError`. No invoice is written and
the tax is never shown as "0.00".

An issued invoice is a frozen copy (contracts/tax_result.schema.json, `invoiceSnapshot`).
Opening it is a read. It never looks at today's rule table, so a later rate change cannot
change the original date, rate or amount.

`InvoiceBook` persists issued invoices in the site database (`PLT Tax Invoice`) by default.
`InMemoryInvoiceStore` exists strictly for isolated unit tests. Duplicate purchase calls are
handled by the idempotency layer (AJA-1750).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import threading
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from platform_core.sanctions_screening import (
	SanctionsScreeningGate,
	SanctionsScreeningInput,
	has_configured_screening_provider,
)
from platform_core.tax_quote import quote

INVOICE_DOCTYPE = "PLT Tax Invoice"
UNKNOWN_TAX = ("service_unavailable", "not_calculated")
KEY_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")


class PurchaseBlockedError(Exception):
	"""The tax is not known, so the purchase cannot finish.

	`tax_status` is the first unknown status found, with "service_unavailable" before
	"not_calculated". `reason_codes` lists that status's reason codes in line order, once each.
	"""

	def __init__(self, tax_status: str, reason_codes: list[str]):
		super().__init__(f"purchase blocked: {tax_status} {reason_codes}")
		self.tax_status = tax_status
		self.reason_codes = reason_codes
		self.label_key_short = f"tax.status.{tax_status}.short"
		self.label_key_long = f"tax.status.{tax_status}.long"


class InvoiceStore(Protocol):
	"""Persistence port for immutable frozen invoice snapshots."""

	def count(self) -> int: ...

	def write_frozen(
		self,
		invoice_number: str,
		snapshot_text: str,
		*,
		issued_on: str,
		currency: str,
		gross_amount: str,
	) -> None: ...

	def read_frozen(self, invoice_number: str) -> str: ...


class InMemoryInvoiceStore:
	"""In-memory invoice store strictly for unit tests."""

	def __init__(self, records: dict[str, str] | None = None) -> None:
		self._records: dict[str, str] = records if records is not None else {}
		self._lock = threading.Lock()

	def count(self) -> int:
		return len(self._records)

	def write_frozen(
		self,
		invoice_number: str,
		snapshot_text: str,
		*,
		issued_on: str,
		currency: str,
		gross_amount: str,
	) -> None:
		del issued_on, currency, gross_amount
		# The lookup and the write share one lock. Two calls cannot both see a free number.
		with self._lock:
			known = self._records.get(invoice_number)
			if known is not None and known != snapshot_text:
				raise ValueError(f"invoice {invoice_number} is already issued with other values")
			self._records[invoice_number] = snapshot_text

	def read_frozen(self, invoice_number: str) -> str:
		return self._records[invoice_number]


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


def _invoice_metadata(invoice: Mapping[str, Any]) -> tuple[str, str, str]:
	raw_issued = invoice.get("issued_on")
	issued_on = str(raw_issued) if raw_issued is not None else ""
	raw_currency = invoice.get("currency")
	currency = str(raw_currency) if raw_currency is not None else ""
	totals = invoice.get("totals")
	gross_entry = totals.get("gross") if isinstance(totals, Mapping) else invoice.get("gross")
	if isinstance(gross_entry, Mapping):
		gross_amount = str(gross_entry.get("value", "0.00"))
	elif gross_entry is not None:
		gross_amount = str(gross_entry)
	else:
		gross_amount = "0.00"
	return issued_on, currency, gross_amount


class DatabaseInvoiceStore:
	"""Site-database store writing immutable `PLT Tax Invoice` records."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime
		self._lock = threading.Lock()

	def _active_runtime(self) -> Any:
		if self._runtime is not None:
			active = self._runtime
		else:
			try:
				import frappe as active
			except ModuleNotFoundError as exc:
				raise RuntimeError("DatabaseInvoiceStore requires an active Frappe site database.") from exc
		database = getattr(active, "db", None)
		if (
			database is None
			or not callable(getattr(database, "get_value", None))
			or not callable(getattr(active, "get_doc", None))
		):
			raise RuntimeError("DatabaseInvoiceStore requires an active Frappe site database.")
		return active

	def count(self) -> int:
		active = self._active_runtime()
		return int(active.db.count(INVOICE_DOCTYPE))

	def write_frozen(
		self,
		invoice_number: str,
		snapshot_text: str,
		*,
		issued_on: str,
		currency: str,
		gross_amount: str,
	) -> None:
		with self._lock:
			active = self._active_runtime()
			row_name = _invoice_row_name(invoice_number)
			document = active.get_doc(
				{
					"doctype": INVOICE_DOCTYPE,
					"name": row_name,
					"invoice_number": invoice_number,
					"issued_on": issued_on,
					"currency": currency,
					"gross_amount": gross_amount,
					"snapshot_json": snapshot_text,
				}
			)
			try:
				document.db_insert()
			except Exception as error:
				if not _is_duplicate_entry(active, error):
					raise
				stored_row = active.db.get_value(
					INVOICE_DOCTYPE,
					row_name,
					["invoice_number", "gross_amount", "snapshot_json"],
					as_dict=True,
				)
				if not stored_row:
					raise
				stored_number = _read_field(stored_row, "invoice_number")
				stored_gross = _read_field(stored_row, "gross_amount")
				stored_snapshot = _read_field(stored_row, "snapshot_json")
				if (
					stored_number != invoice_number
					or stored_gross != gross_amount
					or stored_snapshot != snapshot_text
				):
					raise ValueError(
						f"invoice {invoice_number} is already issued with other values"
					) from None
				return
			_commit_database(active)

	def read_frozen(self, invoice_number: str) -> str:
		active = self._active_runtime()
		row_name = _invoice_row_name(invoice_number)
		stored_row = active.db.get_value(
			INVOICE_DOCTYPE,
			row_name,
			["invoice_number", "snapshot_json"],
			as_dict=True,
		)
		if not stored_row:
			raise KeyError(invoice_number)
		stored_number = _read_field(stored_row, "invoice_number")
		stored_snapshot = _read_field(stored_row, "snapshot_json")
		if stored_number != invoice_number or not isinstance(stored_snapshot, str):
			raise KeyError(invoice_number)
		return stored_snapshot


class InvoiceBook:
	"""Stores issued invoices as frozen JSON text. Every open returns a fresh copy."""

	def __init__(self, store: InvoiceStore | None = None) -> None:
		if store is not None and not all(
			callable(getattr(store, method_name, None))
			for method_name in ("count", "write_frozen", "read_frozen")
		):
			raise TypeError("InvoiceBook requires a valid InvoiceStore.")
		self._store: InvoiceStore = DatabaseInvoiceStore() if store is None else store

	def __len__(self) -> int:
		return self._store.count()

	def issue(self, invoice: Mapping[str, Any]) -> None:
		number = invoice["invoice_number"]
		if not isinstance(number, str) or not number:
			raise ValueError("a purchase needs an invoice number as text")
		text = json.dumps(invoice, sort_keys=True, ensure_ascii=False)
		issued_on, currency, gross_amount = _invoice_metadata(invoice)
		self._store.write_frozen(
			number,
			text,
			issued_on=issued_on,
			currency=currency,
			gross_amount=gross_amount,
		)

	def open(self, invoice_number: str) -> dict[str, Any]:
		"""Read an issued invoice. Raises KeyError when the number is unknown."""
		if not isinstance(invoice_number, str) or not invoice_number:
			raise KeyError(invoice_number)
		return json.loads(self._store.read_frozen(invoice_number))


def _blocked(lines: Sequence[Mapping[str, Any]]) -> PurchaseBlockedError | None:
	for status in UNKNOWN_TAX:
		reasons = [line["reason_code"] for line in lines if line["tax_status"] == status]
		if reasons:
			return PurchaseBlockedError(status, list(dict.fromkeys(reasons)))
	return None


def purchase(
	lines: Sequence[Mapping[str, Any]],
	*,
	billing_country: str,
	currency: str,
	discount: Any,
	rules: Mapping[str, Mapping[str, Any]] | None,
	idempotency_key: str | None,
	invoice_number: str,
	issued_on: datetime.date,
	book: InvoiceBook | None = None,
	buyer_tax_id: str | None = None,
	rules_timed_out: bool = False,
	organization_name: str | None = None,
	payment_country: str | None = None,
	screening_gate: SanctionsScreeningGate | None = None,
) -> dict[str, Any]:
	"""Price the lines, then issue the invoice. Raises PurchaseBlockedError when the tax is unknown."""
	if not isinstance(idempotency_key, str) or not KEY_PATTERN.fullmatch(idempotency_key):
		raise ValueError("a purchase needs an idempotency key (contracts/idempotency.md)")
	if not isinstance(invoice_number, str) or not invoice_number:
		raise ValueError("a purchase needs an invoice number as text")
	if not isinstance(issued_on, datetime.date) or isinstance(issued_on, datetime.datetime):
		raise TypeError("issued_on must be a date")

	if (
		screening_gate is not None
		or organization_name is not None
		or payment_country is not None
		or has_configured_screening_provider()
	):
		active_screening = (
			SanctionsScreeningGate.from_settings() if screening_gate is None else screening_gate
		)
		active_screening.require_clear(
			SanctionsScreeningInput(
				billing_country=billing_country,
				organization_name=organization_name or "",
				payment_country=billing_country if payment_country is None else payment_country,
			),
			reference_doctype=INVOICE_DOCTYPE,
			reference_name=idempotency_key,
		)

	active_book = InvoiceBook() if book is None else book
	priced = quote(
		lines,
		billing_country=billing_country,
		currency=currency,
		discount=discount,
		rules=rules,
		buyer_tax_id=buyer_tax_id,
		rules_timed_out=rules_timed_out,
	)
	blocked = _blocked(priced["lines"])
	if blocked is not None:
		raise blocked

	invoice = {
		"invoice_number": invoice_number,
		"issued_on": issued_on.isoformat(),
		"currency": priced["currency"],
		"lines": priced["lines"],
		"totals": priced["totals"],
	}
	active_book.issue(invoice)
	return {
		**priced,
		"operation": "purchase",
		"idempotency_key": idempotency_key,
		"invoice": active_book.open(invoice_number),
	}
