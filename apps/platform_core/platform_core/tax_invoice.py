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
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from platform_core.private_countries import refuse_private_country
from platform_core.sanctions_screening import (
	SanctionsScreeningGate,
	SanctionsScreeningInput,
	has_configured_screening_provider,
)
from platform_core.sdk.foreign_amount import (
	CurrencyExchangeRates,
	MissingExchangeRateError,
	RateProvider,
	RateQuote,
	record_foreign_amount,
)
from platform_core.tax_quote import quote

INVOICE_DOCTYPE = "PLT Tax Invoice"
UNKNOWN_TAX = ("service_unavailable", "not_calculated")
MISSING_EXCHANGE_RATE_REASON = "MISSING_EXCHANGE_RATE"
KEY_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")


class PurchaseBlockedError(Exception):
	"""A tax or invoice rule prevents the purchase.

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


def _clean_currency_code(raw_code: object) -> str | None:
	if not isinstance(raw_code, str):
		return None
	cleaned = raw_code.strip().upper()
	return cleaned if _CURRENCY_PATTERN.fullmatch(cleaned) else None


def _require_currency_code(raw_code: object, field_name: str) -> str:
	cleaned = _clean_currency_code(raw_code)
	if cleaned is None:
		raise ValueError(f"{field_name} must be a three-letter ISO 4217 currency code")
	return cleaned


@dataclass(frozen=True, slots=True)
class ReportingValuation:
	"""Frozen reporting-currency conversion or missing-rate reason for an issued invoice (CC-P288)."""

	reporting_currency: str
	reporting_amount: dict[str, str] | None
	reason_code: str | None


class ReportingCurrencyReader(Protocol):
	"""Service resolving the effective tenant reporting currency for an invoice."""

	def reporting_currency(self, *, transaction_currency: str) -> str: ...


class StaticReportingCurrencyReader:
	"""In-memory reporting currency reader falling back to the transaction currency when empty."""

	def __init__(self, configured_currency: str | None = None) -> None:
		if configured_currency is not None and (
			not isinstance(configured_currency, str)
			or (configured_currency.strip() and _clean_currency_code(configured_currency) is None)
		):
			raise ValueError("configured_currency must be empty or a three-letter ISO 4217 currency code")
		self._configured = _clean_currency_code(configured_currency)

	def reporting_currency(self, *, transaction_currency: str) -> str:
		fallback = _require_currency_code(transaction_currency, "transaction_currency")
		return self._configured or fallback


class SiteReportingCurrencyReader:
	"""Read the tenant `reporting_currency` default, falling back to `transaction_currency` (CC-P288)."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _database(self) -> Any:
		active = self._runtime
		if active is None:
			active = sys.modules.get("frappe")
		return getattr(active, "db", None) if active is not None else None

	def reporting_currency(self, *, transaction_currency: str) -> str:
		fallback = _require_currency_code(transaction_currency, "transaction_currency")
		database = self._database()
		if database is None or not callable(getattr(database, "get_default", None)):
			return fallback
		configured_reporting = _clean_currency_code(database.get_default("reporting_currency"))
		if configured_reporting is not None:
			return configured_reporting
		configured_transaction = _clean_currency_code(database.get_default("transaction_currency"))
		return configured_transaction or fallback


class SiteExchangeRateProvider:
	"""Default RateProvider reading exact-date rates from the site's Currency Exchange records."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def rate(
		self,
		currency: str,
		base_currency: str,
		on_date: datetime.date,
	) -> RateQuote | None:
		active = self._runtime
		if active is None:
			active = sys.modules.get("frappe")
			if active is None:
				try:
					import frappe as active
				except ModuleNotFoundError:
					return None
		database = getattr(active, "db", None)
		if database is None or not callable(getattr(database, "get_value", None)):
			return None
		return CurrencyExchangeRates(db=database).rate(currency, base_currency, on_date)


class InvoiceReportingConverter:
	"""Convert an invoice total into the tenant reporting currency on the exact issue date (CC-P288)."""

	def __init__(
		self,
		rate_provider: RateProvider | None = None,
		currency_reader: ReportingCurrencyReader | None = None,
	) -> None:
		if rate_provider is not None and not callable(getattr(rate_provider, "rate", None)):
			raise TypeError("InvoiceReportingConverter requires a rate_provider with a rate() method.")
		if currency_reader is not None and not callable(
			getattr(currency_reader, "reporting_currency", None)
		):
			raise TypeError(
				"InvoiceReportingConverter requires a currency_reader with reporting_currency()."
			)
		self._rate_provider: RateProvider = (
			SiteExchangeRateProvider() if rate_provider is None else rate_provider
		)
		self._currency_reader: ReportingCurrencyReader = (
			SiteReportingCurrencyReader() if currency_reader is None else currency_reader
		)

	def convert(
		self,
		*,
		gross_amount: str,
		transaction_currency: str,
		issued_on: datetime.date,
		reporting_currency: str | None = None,
	) -> ReportingValuation:
		cleaned_transaction = _require_currency_code(transaction_currency, "transaction_currency")
		if reporting_currency is None or (
			isinstance(reporting_currency, str) and not reporting_currency.strip()
		):
			target_currency = self._currency_reader.reporting_currency(
				transaction_currency=cleaned_transaction
			)
		else:
			target_currency = _require_currency_code(reporting_currency, "reporting_currency")
		try:
			recorded = record_foreign_amount(
				Decimal(gross_amount),
				cleaned_transaction,
				issued_on,
				self._rate_provider,
				base_currency=target_currency,
			)
		except MissingExchangeRateError:
			return ReportingValuation(
				reporting_currency=target_currency,
				reporting_amount=None,
				reason_code=MISSING_EXCHANGE_RATE_REASON,
			)
		return ReportingValuation(
			reporting_currency=target_currency,
			reporting_amount=recorded.to_dict(),
			reason_code=None,
		)


class InvoiceTerms:
	"""Read invoice_country_rules from the active site's site_config.json at issue time."""

	def snapshot(
		self,
		*,
		country: str,
		issued_on: datetime.date,
		due_on: datetime.date | None,
		public_buyer: bool,
		procurement_code: str | None,
	) -> dict[str, Any]:
		if not isinstance(public_buyer, bool):
			raise TypeError("public_buyer must be a boolean")
		fields: dict[str, Any] = {}
		if due_on is None and not public_buyer and procurement_code is None:
			return fields

		config = getattr(sys.modules.get("frappe"), "conf", None) or {}
		rule = config.get("invoice_country_rules", {}).get(country, {})
		if due_on is not None:
			if not isinstance(due_on, datetime.date) or isinstance(due_on, datetime.datetime):
				raise TypeError("due_on must be a date")
			days = (due_on - issued_on).days
			if days < 0:
				raise PurchaseBlockedError("invalid_invoice", ["INVALID_DUE_DATE"])
			limit = rule.get("max_days")
			if limit is not None:
				if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
					raise ValueError("max_days must be a non-negative integer")
				if days > limit:
					raise PurchaseBlockedError("invalid_invoice", ["INVOICE_TERM_EXCEEDED"])
			fields["due_on"] = due_on.isoformat()

		if public_buyer:
			fields["public_buyer"] = True
		if procurement_code is not None:
			pattern = rule.get("procurement_code_pattern")
			if (
				not public_buyer
				or not isinstance(procurement_code, str)
				or not procurement_code.strip()
				or (pattern is not None and not re.fullmatch(pattern, procurement_code))
			):
				raise PurchaseBlockedError("invalid_invoice", ["INVALID_PROCUREMENT_CODE"])
			fields["procurement_code"] = procurement_code
		return fields


def _check_purchase_request(idempotency_key: Any, invoice_number: Any, issued_on: Any) -> None:
	"""Refuse a purchase whose key, invoice number or date is not usable."""
	if not isinstance(idempotency_key, str) or not KEY_PATTERN.fullmatch(idempotency_key):
		raise ValueError("a purchase needs an idempotency key (contracts/idempotency.md)")
	if not isinstance(invoice_number, str) or not invoice_number:
		raise ValueError("a purchase needs an invoice number as text")
	if not isinstance(issued_on, datetime.date) or isinstance(issued_on, datetime.datetime):
		raise TypeError("issued_on must be a date")


class InvoiceIssuer:
	"""Issue frozen tax invoices with constructor-injected persistence and reporting valuation."""

	def __init__(
		self,
		book: InvoiceBook | None = None,
		reporting_converter: InvoiceReportingConverter | None = None,
		terms: InvoiceTerms | None = None,
	) -> None:
		if book is not None and not all(
			callable(getattr(book, method_name, None)) for method_name in ("issue", "open")
		):
			raise TypeError("InvoiceIssuer requires an InvoiceBook with issue() and open().")
		if reporting_converter is not None and not callable(
			getattr(reporting_converter, "convert", None)
		):
			raise TypeError("InvoiceIssuer requires a reporting_converter with convert().")
		self._terms = InvoiceTerms() if terms is None else terms
		self._book = InvoiceBook() if book is None else book
		self._reporting_converter = (
			InvoiceReportingConverter() if reporting_converter is None else reporting_converter
		)

	def purchase(
		self,
		lines: Sequence[Mapping[str, Any]],
		*,
		billing_country: str,
		currency: str,
		discount: Any,
		rules: Mapping[str, Mapping[str, Any]] | None,
		idempotency_key: str | None,
		invoice_number: str,
		issued_on: datetime.date,
		due_on: datetime.date | None = None,
		public_buyer: bool = False,
		procurement_code: str | None = None,
		buyer_tax_id: str | None = None,
		rules_timed_out: bool = False,
		reporting_currency: str | None = None,
	) -> dict[str, Any]:
		_check_purchase_request(idempotency_key, invoice_number, issued_on)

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

		terms = self._terms.snapshot(
			country=priced["billing_country"],
			issued_on=issued_on,
			due_on=due_on,
			public_buyer=public_buyer,
			procurement_code=procurement_code,
		)
		valuation = self._reporting_converter.convert(
			gross_amount=priced["totals"]["gross"]["value"],
			transaction_currency=priced["currency"],
			issued_on=issued_on,
			reporting_currency=reporting_currency,
		)
		invoice = {
			**terms,
			"invoice_number": invoice_number,
			"issued_on": issued_on.isoformat(),
			"currency": priced["currency"],
			"lines": priced["lines"],
			"totals": priced["totals"],
			"reporting_currency": valuation.reporting_currency,
			"reporting_amount": valuation.reporting_amount,
			"reporting_reason_code": valuation.reason_code,
		}
		self._book.issue(invoice)
		return {
			**priced,
			"operation": "purchase",
			"idempotency_key": idempotency_key,
			"reporting_currency": valuation.reporting_currency,
			"reporting_amount": valuation.reporting_amount,
			"reporting_reason_code": valuation.reason_code,
			"invoice": self._book.open(invoice_number),
		}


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
	due_on: datetime.date | None = None,
	public_buyer: bool = False,
	procurement_code: str | None = None,
	book: InvoiceBook | None = None,
	buyer_tax_id: str | None = None,
	rules_timed_out: bool = False,
	reporting_currency: str | None = None,
	rate_provider: RateProvider | None = None,
	reporting_converter: InvoiceReportingConverter | None = None,
	organization_name: str | None = None,
	payment_country: str | None = None,
	screening_gate: SanctionsScreeningGate | None = None,
) -> dict[str, Any]:
	"""Price the lines, then issue the invoice. Raises PurchaseBlockedError when the tax is unknown."""
	if reporting_converter is not None and rate_provider is not None:
		raise ValueError("pass either reporting_converter or rate_provider, not both")
	_check_purchase_request(idempotency_key, invoice_number, issued_on)
	refuse_private_country(billing_country, payment_country)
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

	active_converter = (
		reporting_converter
		if reporting_converter is not None
		else InvoiceReportingConverter(rate_provider=rate_provider)
	)
	return InvoiceIssuer(book=book, reporting_converter=active_converter).purchase(
		lines,
		billing_country=billing_country,
		currency=currency,
		discount=discount,
		rules=rules,
		idempotency_key=idempotency_key,
		invoice_number=invoice_number,
		issued_on=issued_on,
		due_on=due_on,
		public_buyer=public_buyer,
		procurement_code=procurement_code,
		buyer_tax_id=buyer_tax_id,
		rules_timed_out=rules_timed_out,
		reporting_currency=reporting_currency,
	)
