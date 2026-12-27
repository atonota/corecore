# SPDX-License-Identifier: MIT
"""Reseller commission settings, ledger entries and domain service (CC-P340).

Commission rates live in dated `PLT Reseller Commission Rate` records, seeded initially from
`commission_rates.json` without hardcoding any percentage in Python source code.

Each paid customer invoice of a customer linked in `PLT Reseller Customer Link` writes an
immutable `Earned` row in `PLT Reseller Commission Entry` calculated on the tax-exclusive net
amount and freezes the applied percentage and earned amount. Refunding an invoice writes an
immutable `Reversal` row using that invoice's original frozen percentage.
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import json
import re
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

import frappe

from platform_core.reseller import customers

TRANSLATION_CONTEXT = "platform_core.reseller"
LINK_DOCTYPE = "PLT Reseller Customer Link"
RATE_DOCTYPE = "PLT Reseller Commission Rate"
ENTRY_DOCTYPE = "PLT Reseller Commission Entry"

RESELLER_ADMIN_ROLE = "Reseller Admin"
PLATFORM_OPERATOR_ROLE = "Platform Operator"

MAX_TEXT_LENGTH = 140
MAX_NOTE_LENGTH = 280
MAX_PAGE_LENGTH = 100
MAX_START_OFFSET = 2147483647

CENT = Decimal("0.01")
HUNDRED = Decimal("100")
ZERO = Decimal("0.00")
MAX_PERCENT = Decimal("100.00")

ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
SEED_FILE = Path(__file__).with_name("commission_rates.json")


class ResellerCommissionError(Exception):
	"""Base domain error of the reseller commission module."""


class ResellerAccessDeniedError(ResellerCommissionError):
	"""Caller lacks the required site session or role."""


class InvalidPaginationError(ResellerCommissionError):
	"""`start` or `page_length` is outside its allowed integer range."""


class CommissionValidationError(ResellerCommissionError):
	"""Input values or state transitions violate commission rules."""


class CommissionRateNotConfiguredError(CommissionValidationError):
	"""No dated commission rate record applies to the payment date."""


class CommissionEntryNotFoundError(ResellerCommissionError):
	"""No earned commission entry exists for the given invoice number."""


@dataclass(frozen=True)
class CommissionRateSetting:
	"""One immutable dated reseller commission percentage record."""

	name: str
	effective_from: str
	commission_rate: Decimal
	decision_note: str | None = None

	def to_dict(self) -> dict[str, str | None]:
		return {
			"name": self.name,
			"effective_from": self.effective_from,
			"commission_rate": _format_decimal(self.commission_rate),
			"decision_note": self.decision_note,
		}


@dataclass(frozen=True)
class CommissionEntry:
	"""One immutable earned or reversal row in the reseller commission ledger."""

	entry_id: str
	entry_key: str
	reseller_tenant: str
	customer_tenant: str
	invoice_number: str
	entry_type: str
	currency: str
	net_amount: Decimal
	commission_rate: Decimal
	commission_amount: Decimal
	occurred_on: str
	payment_reference: str | None = None

	def to_dict(self) -> dict[str, str]:
		return {
			"entry_id": self.entry_id,
			"customer_tenant": self.customer_tenant,
			"invoice_number": self.invoice_number,
			"entry_type": self.entry_type,
			"currency": self.currency,
			"net_amount": _format_decimal(self.net_amount),
			"commission_rate": _format_decimal(self.commission_rate),
			"commission_amount": _format_decimal(self.commission_amount),
			"occurred_on": self.occurred_on,
		}


class ResellerCallContext(Protocol):
	"""Server-side caller and serving tenant context."""

	def current_user(self) -> str: ...

	def current_roles(self) -> Sequence[str]: ...

	def current_site(self) -> str: ...


class CustomerLinkStore(Protocol):
	"""Lookup port resolving which reseller tenant owns a linked customer tenant."""

	def find_reseller(self, customer_tenant: str) -> str | None: ...


class CommissionRateStore(Protocol):
	"""Persistence port for dated reseller commission percentage settings."""

	def count(self) -> int: ...

	def seed_if_empty(self, seed_rows: Sequence[Mapping[str, Any]]) -> None: ...

	def add_rate(
		self,
		*,
		effective_from: str,
		commission_rate: Decimal,
		decision_note: str | None,
	) -> CommissionRateSetting: ...

	def rate_for_date(self, target_date: str) -> CommissionRateSetting | None: ...


class CommissionEntryStore(Protocol):
	"""Persistence port for immutable earned and reversal commission ledger rows."""

	def find_by_key(self, entry_key: str) -> CommissionEntry | None: ...

	def find_earned(self, invoice_number: str) -> CommissionEntry | None: ...

	def list_reversals(self, invoice_number: str) -> Sequence[CommissionEntry]: ...

	def save_entry(
		self,
		*,
		entry_key: str,
		reseller_tenant: str,
		customer_tenant: str,
		invoice_number: str,
		entry_type: str,
		currency: str,
		net_amount: Decimal,
		commission_rate: Decimal,
		commission_amount: Decimal,
		occurred_on: str,
		payment_reference: str | None,
	) -> CommissionEntry: ...

	def list_for_reseller(
		self,
		reseller_tenant: str,
		*,
		start: int,
		page_length: int,
	) -> Sequence[CommissionEntry]: ...


def _format_decimal(amount: Decimal) -> str:
	return f"{amount.quantize(CENT, rounding=ROUND_HALF_UP):.2f}"


def _parse_exact_decimal(raw_value: Any, field_label: str) -> Decimal:
	if isinstance(raw_value, (float, bool)) or raw_value is None:
		raise CommissionValidationError(f"{field_label} must be decimal text.")
	text = str(raw_value).strip()
	if not text:
		raise CommissionValidationError(f"{field_label} must not be empty.")
	try:
		parsed = Decimal(text)
	except InvalidOperation as exc:
		raise CommissionValidationError(f"{field_label} is not a valid decimal number.") from exc
	if not parsed.is_finite() or parsed != parsed.quantize(CENT):
		raise CommissionValidationError(f"{field_label} must have at most two decimal places.")
	return parsed.quantize(CENT)


def _parse_iso_date(raw_date: Any, field_label: str) -> str:
	if raw_date in (None, ""):
		return datetime.date.today().isoformat()
	if isinstance(raw_date, datetime.date) and not isinstance(raw_date, datetime.datetime):
		return raw_date.isoformat()
	if not isinstance(raw_date, str) or not ISO_DATE_PATTERN.fullmatch(raw_date.strip()):
		raise CommissionValidationError(f"{field_label} must be an ISO-8601 date (YYYY-MM-DD).")
	cleaned = raw_date.strip()
	try:
		datetime.date.fromisoformat(cleaned)
	except ValueError as exc:
		raise CommissionValidationError(f"{field_label} is not a valid calendar date.") from exc
	return cleaned


def _clean_identifier(raw_value: Any, field_label: str, *, max_length: int = MAX_TEXT_LENGTH) -> str:
	if not isinstance(raw_value, str):
		raise CommissionValidationError(f"{field_label} is required.")
	cleaned = raw_value.strip()
	if not cleaned or len(cleaned) > max_length:
		raise CommissionValidationError(
			f"{field_label} must be between 1 and {max_length} characters."
		)
	return cleaned


def _clean_optional_text(raw_value: Any, field_label: str, *, max_length: int) -> str | None:
	if raw_value is None:
		return None
	if not isinstance(raw_value, str):
		raise CommissionValidationError(f"{field_label} must be text.")
	cleaned = raw_value.strip()
	if not cleaned:
		return None
	if len(cleaned) > max_length:
		raise CommissionValidationError(f"{field_label} can have at most {max_length} characters.")
	return cleaned


def _clean_currency(raw_currency: Any) -> str:
	if raw_currency in (None, ""):
		return "TRY"
	if not isinstance(raw_currency, str):
		raise CommissionValidationError("Currency must be a three-letter ISO-4217 code.")
	cleaned = raw_currency.strip().upper()
	if not CURRENCY_PATTERN.fullmatch(cleaned):
		raise CommissionValidationError("Currency must be three uppercase ASCII letters.")
	return cleaned


def _parse_whole(raw_value: object, name: str, minimum: int, maximum: int) -> int:
	if isinstance(raw_value, bool):
		raise InvalidPaginationError(f"{name} must be a whole number in range.")
	number: int | None = None
	if type(raw_value) is int:
		number = raw_value
	elif type(raw_value) is str and raw_value.isdecimal():
		number = int(raw_value)
	if number is None or number < minimum or number > maximum:
		raise InvalidPaginationError(f"{name} must be a whole number in range.")
	return number


def _earned_entry_key(invoice_number: str) -> str:
	return hashlib.sha256(f"earned:{invoice_number}".encode()).hexdigest()


def _reversal_entry_key(invoice_number: str, refund_reference: str) -> str:
	return hashlib.sha256(f"reversal:{invoice_number}:{refund_reference}".encode()).hexdigest()


def _read_field(row: Any, key: str) -> Any:
	if isinstance(row, Mapping):
		return row.get(key)
	return getattr(row, key, None)


def _is_duplicate_entry(runtime: Any, error: BaseException) -> bool:
	database = getattr(runtime, "db", None)
	checker = getattr(database, "is_duplicate_entry", None)
	if callable(checker) and checker(error):
		return True
	dup_cls = getattr(runtime, "DuplicateEntryError", None)
	if isinstance(dup_cls, type) and issubclass(dup_cls, BaseException) and isinstance(error, dup_cls):
		return True
	return error.__class__.__name__ == "DuplicateEntryError"


def load_seed_commission_rates(seed_path: Path = SEED_FILE) -> list[dict[str, str]]:
	"""Load initial dated commission rate records from `commission_rates.json`."""
	raw_entries = json.loads(seed_path.read_text(encoding="utf-8"))
	if not isinstance(raw_entries, list):
		raise ValueError("commission_rates.json must hold a JSON list of dated rate records.")
	validated: list[dict[str, str]] = []
	for seed_entry in raw_entries:
		if not isinstance(seed_entry, Mapping):
			raise ValueError("Each seed commission rate record must be a JSON object.")
		effective = _parse_iso_date(seed_entry.get("effective_from"), "effective_from")
		rate = _parse_exact_decimal(seed_entry.get("commission_rate"), "commission_rate")
		if rate < ZERO or rate > MAX_PERCENT:
			raise ValueError("Seed commission rate must be between 0.00 and 100.00.")
		note = _clean_optional_text(
			seed_entry.get("decision_note"),
			"decision_note",
			max_length=MAX_NOTE_LENGTH,
		)
		validated.append(
			{
				"effective_from": effective,
				"commission_rate": _format_decimal(rate),
				"decision_note": note or "",
			}
		)
	return validated


class StaticResellerCallContext:
	"""Explicit caller and site context used by isolated unit tests."""

	def __init__(self, *, user: str, roles: Sequence[str], site: str) -> None:
		self._user = user
		self._roles = tuple(roles)
		self._site = site

	def current_user(self) -> str:
		return self._user

	def current_roles(self) -> Sequence[str]:
		return self._roles

	def current_site(self) -> str:
		return self._site


class FrappeResellerCallContext:
	"""Reads session user, assigned roles, and serving site from the active Frappe runtime."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _active(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def current_user(self) -> str:
		active = self._active()
		user = getattr(getattr(active, "session", None), "user", None)
		return user.strip() if isinstance(user, str) else ""

	def current_roles(self) -> Sequence[str]:
		active = self._active()
		user = self.current_user()
		if not user or user == "Guest":
			return ()
		return tuple(active.get_roles(user))

	def current_site(self) -> str:
		active = self._active()
		site = getattr(getattr(active, "local", None), "site", None)
		return site.strip() if isinstance(site, str) else ""


class InMemoryCustomerLinkStore:
	"""In-memory `CustomerLinkStore` for isolated unit tests."""

	def __init__(self, links: Mapping[str, str] | None = None) -> None:
		self._links = dict(links or {})

	def find_reseller(self, customer_tenant: str) -> str | None:
		reseller = self._links.get(customer_tenant)
		return reseller.strip() if isinstance(reseller, str) and reseller.strip() else None


class DatabaseCustomerLinkStore:
	"""Reads `PLT Reseller Customer Link` from the active Frappe site database."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _active(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def find_reseller(self, customer_tenant: str) -> str | None:
		active = self._active()
		found = active.db.get_value(
			LINK_DOCTYPE,
			{"customer_tenant": customer_tenant},
			"reseller_tenant",
		)
		return found.strip() if isinstance(found, str) and found.strip() else None


class InMemoryCommissionRateStore:
	"""In-memory `CommissionRateStore` for isolated unit tests."""

	def __init__(self, initial_rates: Sequence[CommissionRateSetting] | None = None) -> None:
		self._rows: list[tuple[int, CommissionRateSetting]] = []
		self._sequence = 0
		self._lock = threading.RLock()
		for rate_setting in initial_rates or ():
			self._sequence += 1
			self._rows.append((self._sequence, rate_setting))

	def count(self) -> int:
		with self._lock:
			return len(self._rows)

	def seed_if_empty(self, seed_rows: Sequence[Mapping[str, Any]]) -> None:
		with self._lock:
			if self._rows:
				return
			for row in seed_rows:
				self.add_rate(
					effective_from=str(row["effective_from"]),
					commission_rate=_parse_exact_decimal(row["commission_rate"], "commission_rate"),
					decision_note=_clean_optional_text(
						row.get("decision_note"),
						"decision_note",
						max_length=MAX_NOTE_LENGTH,
					),
				)

	def add_rate(
		self,
		*,
		effective_from: str,
		commission_rate: Decimal,
		decision_note: str | None,
	) -> CommissionRateSetting:
		with self._lock:
			self._sequence += 1
			record = CommissionRateSetting(
				name=f"rate-{self._sequence:04d}",
				effective_from=effective_from,
				commission_rate=commission_rate,
				decision_note=decision_note,
			)
			self._rows.append((self._sequence, record))
			return record

	def rate_for_date(self, target_date: str) -> CommissionRateSetting | None:
		with self._lock:
			eligible = [
				(seq, rate_setting)
				for seq, rate_setting in self._rows
				if rate_setting.effective_from <= target_date
			]
			if not eligible:
				return None
			eligible.sort(key=lambda pair: (pair[1].effective_from, pair[0]), reverse=True)
			return eligible[0][1]


class DatabaseCommissionRateStore:
	"""Site-database store writing immutable `PLT Reseller Commission Rate` records."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime
		self._lock = threading.RLock()

	def _active(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def count(self) -> int:
		active = self._active()
		return int(active.db.count(RATE_DOCTYPE))

	def seed_if_empty(self, seed_rows: Sequence[Mapping[str, Any]]) -> None:
		with self._lock:
			active = self._active()
			if not active.db.exists("DocType", RATE_DOCTYPE):
				return
			if int(active.db.count(RATE_DOCTYPE)) > 0:
				return
			for index, row in enumerate(seed_rows, start=1):
				effective = str(row["effective_from"])
				rate_text = _format_decimal(
					_parse_exact_decimal(row["commission_rate"], "commission_rate")
				)
				note = _clean_optional_text(
					row.get("decision_note"),
					"decision_note",
					max_length=MAX_NOTE_LENGTH,
				)
				seed_name = hashlib.sha256(
					f"seed-rate:{index}:{effective}:{rate_text}".encode()
				).hexdigest()[:10]
				document = active.get_doc(
					{
						"doctype": RATE_DOCTYPE,
						"name": seed_name,
						"effective_from": effective,
						"commission_rate": rate_text,
						"decision_note": note,
					}
				)
				try:
					document.db_insert()
				except Exception as error:
					if not _is_duplicate_entry(active, error):
						raise

	def add_rate(
		self,
		*,
		effective_from: str,
		commission_rate: Decimal,
		decision_note: str | None,
	) -> CommissionRateSetting:
		with self._lock:
			active = self._active()
			row_name = hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:10]
			rate_text = _format_decimal(commission_rate)
			document = active.get_doc(
				{
					"doctype": RATE_DOCTYPE,
					"name": row_name,
					"effective_from": effective_from,
					"commission_rate": rate_text,
					"decision_note": decision_note,
				}
			)
			document.db_insert()
			return CommissionRateSetting(
				name=row_name,
				effective_from=effective_from,
				commission_rate=commission_rate,
				decision_note=decision_note,
			)

	def rate_for_date(self, target_date: str) -> CommissionRateSetting | None:
		active = self._active()
		# list-limit: fetches only the single latest dated rate on or before target_date.
		rows = active.db.get_all(
			RATE_DOCTYPE,
			filters={"effective_from": ["<=", target_date]},
			fields=["name", "effective_from", "commission_rate", "decision_note"],
			order_by="effective_from desc, creation desc, name desc",
			limit_page_length=1,
		)
		if not rows:
			return None
		chosen = rows[0]
		return CommissionRateSetting(
			name=str(_read_field(chosen, "name") or ""),
			effective_from=str(_read_field(chosen, "effective_from") or ""),
			commission_rate=_parse_exact_decimal(
				_read_field(chosen, "commission_rate"),
				"commission_rate",
			),
			decision_note=_clean_optional_text(
				_read_field(chosen, "decision_note"),
				"decision_note",
				max_length=MAX_NOTE_LENGTH,
			),
		)


class InMemoryCommissionEntryStore:
	"""In-memory `CommissionEntryStore` for isolated unit tests."""

	def __init__(self) -> None:
		self._by_key: dict[str, CommissionEntry] = {}
		self._ordered: list[CommissionEntry] = []
		self._sequence = 0
		self._lock = threading.RLock()

	def find_by_key(self, entry_key: str) -> CommissionEntry | None:
		with self._lock:
			found = self._by_key.get(entry_key)
			return copy.deepcopy(found) if found is not None else None

	def find_earned(self, invoice_number: str) -> CommissionEntry | None:
		return self.find_by_key(_earned_entry_key(invoice_number))

	def list_reversals(self, invoice_number: str) -> Sequence[CommissionEntry]:
		with self._lock:
			return tuple(
				copy.deepcopy(entry)
				for entry in self._ordered
				if entry.invoice_number == invoice_number and entry.entry_type == "Reversal"
			)

	def save_entry(
		self,
		*,
		entry_key: str,
		reseller_tenant: str,
		customer_tenant: str,
		invoice_number: str,
		entry_type: str,
		currency: str,
		net_amount: Decimal,
		commission_rate: Decimal,
		commission_amount: Decimal,
		occurred_on: str,
		payment_reference: str | None,
	) -> CommissionEntry:
		with self._lock:
			existing = self._by_key.get(entry_key)
			if existing is not None:
				return copy.deepcopy(existing)
			self._sequence += 1
			record = CommissionEntry(
				entry_id=f"comm-{self._sequence:04d}",
				entry_key=entry_key,
				reseller_tenant=reseller_tenant,
				customer_tenant=customer_tenant,
				invoice_number=invoice_number,
				entry_type=entry_type,
				currency=currency,
				net_amount=net_amount,
				commission_rate=commission_rate,
				commission_amount=commission_amount,
				occurred_on=occurred_on,
				payment_reference=payment_reference,
			)
			self._by_key[entry_key] = record
			self._ordered.append(record)
			return record

	def list_for_reseller(
		self,
		reseller_tenant: str,
		*,
		start: int,
		page_length: int,
	) -> Sequence[CommissionEntry]:
		with self._lock:
			matched = [
				copy.deepcopy(entry)
				for entry in self._ordered
				if entry.reseller_tenant == reseller_tenant
			]
			matched.sort(key=lambda ledger_entry: (ledger_entry.occurred_on, ledger_entry.entry_id))
			return tuple(matched[start : start + page_length])


def _entry_from_row(row: Any) -> CommissionEntry:
	raw_ref = _read_field(row, "payment_reference")
	return CommissionEntry(
		entry_id=str(_read_field(row, "name") or ""),
		entry_key=str(_read_field(row, "entry_key") or ""),
		reseller_tenant=str(_read_field(row, "reseller_tenant") or ""),
		customer_tenant=str(_read_field(row, "customer_tenant") or ""),
		invoice_number=str(_read_field(row, "invoice_number") or ""),
		entry_type=str(_read_field(row, "entry_type") or ""),
		currency=str(_read_field(row, "currency") or ""),
		net_amount=_parse_exact_decimal(_read_field(row, "net_amount"), "net_amount"),
		commission_rate=_parse_exact_decimal(_read_field(row, "commission_rate"), "commission_rate"),
		commission_amount=_parse_exact_decimal(
			_read_field(row, "commission_amount"),
			"commission_amount",
		),
		occurred_on=str(_read_field(row, "occurred_on") or ""),
		payment_reference=str(raw_ref) if isinstance(raw_ref, str) and raw_ref else None,
	)


_ENTRY_FIELDS = (
	"name",
	"entry_key",
	"reseller_tenant",
	"customer_tenant",
	"invoice_number",
	"entry_type",
	"currency",
	"net_amount",
	"commission_rate",
	"commission_amount",
	"occurred_on",
	"payment_reference",
)


class DatabaseCommissionEntryStore:
	"""Site-database store writing immutable `PLT Reseller Commission Entry` records."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime
		self._lock = threading.RLock()

	def _active(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def find_by_key(self, entry_key: str) -> CommissionEntry | None:
		active = self._active()
		stored = active.db.get_value(
			ENTRY_DOCTYPE,
			{"entry_key": entry_key},
			list(_ENTRY_FIELDS),
			as_dict=True,
		)
		if not stored:
			return None
		return _entry_from_row(stored)

	def find_earned(self, invoice_number: str) -> CommissionEntry | None:
		by_key = self.find_by_key(_earned_entry_key(invoice_number))
		if by_key is not None:
			return by_key
		active = self._active()
		stored = active.db.get_value(
			ENTRY_DOCTYPE,
			{"invoice_number": invoice_number, "entry_type": "Earned"},
			list(_ENTRY_FIELDS),
			as_dict=True,
		)
		return _entry_from_row(stored) if stored else None

	def list_reversals(self, invoice_number: str) -> Sequence[CommissionEntry]:
		active = self._active()
		# list-limit: reversal rows of a single invoice number, bounded by partial refund count.
		rows = active.db.get_all(
			ENTRY_DOCTYPE,
			filters={"invoice_number": invoice_number, "entry_type": "Reversal"},
			fields=list(_ENTRY_FIELDS),
			order_by="creation asc, name asc",
		)
		return tuple(_entry_from_row(row) for row in rows)

	def save_entry(
		self,
		*,
		entry_key: str,
		reseller_tenant: str,
		customer_tenant: str,
		invoice_number: str,
		entry_type: str,
		currency: str,
		net_amount: Decimal,
		commission_rate: Decimal,
		commission_amount: Decimal,
		occurred_on: str,
		payment_reference: str | None,
	) -> CommissionEntry:
		with self._lock:
			active = self._active()
			existing = self.find_by_key(entry_key)
			if existing is not None:
				return existing
			row_name = entry_key[:10]
			if active.db.exists(ENTRY_DOCTYPE, row_name):
				row_name = hashlib.sha256(
					f"{entry_key}:{uuid.uuid4().hex}".encode()
				).hexdigest()[:10]
			document = active.get_doc(
				{
					"doctype": ENTRY_DOCTYPE,
					"name": row_name,
					"entry_key": entry_key,
					"reseller_tenant": reseller_tenant,
					"customer_tenant": customer_tenant,
					"invoice_number": invoice_number,
					"entry_type": entry_type,
					"currency": currency,
					"net_amount": _format_decimal(net_amount),
					"commission_rate": _format_decimal(commission_rate),
					"commission_amount": _format_decimal(commission_amount),
					"occurred_on": occurred_on,
					"payment_reference": payment_reference,
				}
			)
			try:
				document.db_insert()
			except Exception as error:
				if not _is_duplicate_entry(active, error):
					raise
				winner = self.find_by_key(entry_key)
				if winner is None:
					raise
				return winner
			return CommissionEntry(
				entry_id=row_name,
				entry_key=entry_key,
				reseller_tenant=reseller_tenant,
				customer_tenant=customer_tenant,
				invoice_number=invoice_number,
				entry_type=entry_type,
				currency=currency,
				net_amount=net_amount,
				commission_rate=commission_rate,
				commission_amount=commission_amount,
				occurred_on=occurred_on,
				payment_reference=payment_reference,
			)

	def list_for_reseller(
		self,
		reseller_tenant: str,
		*,
		start: int,
		page_length: int,
	) -> Sequence[CommissionEntry]:
		active = self._active()
		# list-limit: server-paged commission ledger rows scoped to the serving reseller site (G-150).
		rows = active.db.get_all(
			ENTRY_DOCTYPE,
			filters={"reseller_tenant": reseller_tenant},
			fields=list(_ENTRY_FIELDS),
			order_by="occurred_on asc, creation asc, name asc",
			limit_start=start,
			limit_page_length=page_length,
		)
		return tuple(_entry_from_row(row) for row in rows)


class ResellerCommissionService:
	"""Domain service managing dated commission rates, earned rows, clawbacks and reseller listing."""

	def __init__(
		self,
		*,
		context: ResellerCallContext,
		link_store: CustomerLinkStore,
		rate_store: CommissionRateStore,
		entry_store: CommissionEntryStore,
	) -> None:
		if not all(
			callable(getattr(context, method_name, None))
			for method_name in ("current_user", "current_roles", "current_site")
		):
			raise TypeError("ResellerCommissionService requires a valid ResellerCallContext.")
		if not callable(getattr(link_store, "find_reseller", None)):
			raise TypeError("ResellerCommissionService requires a valid CustomerLinkStore.")
		if not all(
			callable(getattr(rate_store, method_name, None))
			for method_name in ("count", "seed_if_empty", "add_rate", "rate_for_date")
		):
			raise TypeError("ResellerCommissionService requires a valid CommissionRateStore.")
		if not all(
			callable(getattr(entry_store, method_name, None))
			for method_name in (
				"find_by_key",
				"find_earned",
				"list_reversals",
				"save_entry",
				"list_for_reseller",
			)
		):
			raise TypeError("ResellerCommissionService requires a valid CommissionEntryStore.")

		self._context = context
		self._link_store = link_store
		self._rate_store = rate_store
		self._entry_store = entry_store
		self._lock = threading.RLock()

	def _require_role(self, required_role: str) -> None:
		user = self._context.current_user()
		if not user or user == "Guest":
			raise ResellerAccessDeniedError("You are not permitted to do this.")
		if required_role not in set(self._context.current_roles()):
			raise ResellerAccessDeniedError("You are not permitted to do this.")

	def ensure_initial_rates(self) -> None:
		self._rate_store.seed_if_empty(load_seed_commission_rates())

	def set_commission_rate(
		self,
		commission_rate: Any,
		*,
		effective_from: Any = None,
		decision_note: Any = "",
	) -> CommissionRateSetting:
		self._require_role(PLATFORM_OPERATOR_ROLE)
		parsed_rate = _parse_exact_decimal(commission_rate, "Commission rate")
		if parsed_rate < ZERO or parsed_rate > MAX_PERCENT:
			raise CommissionValidationError("Commission rate must be between 0.00 and 100.00.")
		effective_date = _parse_iso_date(effective_from, "Effective date")
		cleaned_note = _clean_optional_text(
			decision_note,
			"Decision note",
			max_length=MAX_NOTE_LENGTH,
		)
		self.ensure_initial_rates()
		return self._rate_store.add_rate(
			effective_from=effective_date,
			commission_rate=parsed_rate,
			decision_note=cleaned_note,
		)

	def record_paid_invoice(
		self,
		*,
		customer_tenant: Any,
		invoice_number: Any,
		net_amount: Any,
		currency: Any = "TRY",
		paid_on: Any = None,
		payment_reference: Any = "",
		seed_defaults: bool = True,
	) -> CommissionEntry | None:
		self._require_role(PLATFORM_OPERATOR_ROLE)
		cleaned_customer = _clean_identifier(customer_tenant, "Customer tenant")
		cleaned_invoice = _clean_identifier(invoice_number, "Invoice number")
		parsed_net = _parse_exact_decimal(net_amount, "Invoice net amount")
		if parsed_net <= ZERO:
			raise CommissionValidationError("Invoice net amount must be greater than zero.")
		cleaned_currency = _clean_currency(currency)
		payment_date = _parse_iso_date(paid_on, "Payment date")
		cleaned_ref = _clean_optional_text(
			payment_reference,
			"Payment reference",
			max_length=MAX_TEXT_LENGTH,
		)

		reseller_site = self._link_store.find_reseller(cleaned_customer)
		if not reseller_site:
			return None

		with self._lock:
			if seed_defaults:
				self.ensure_initial_rates()
			existing = self._entry_store.find_earned(cleaned_invoice)
			if existing is not None:
				if (
					existing.customer_tenant != cleaned_customer
					or existing.reseller_tenant != reseller_site
					or existing.currency != cleaned_currency
					or existing.net_amount != parsed_net
					or existing.occurred_on != payment_date
				):
					raise CommissionValidationError(
						"Invoice number is already recorded with different payment values."
					)
				return existing

			rate_setting = self._rate_store.rate_for_date(payment_date)
			if rate_setting is None:
				raise CommissionRateNotConfiguredError(
					"No reseller commission rate is configured for the payment date."
				)

			earned_commission = (
				parsed_net * rate_setting.commission_rate / HUNDRED
			).quantize(CENT, rounding=ROUND_HALF_UP)

			return self._entry_store.save_entry(
				entry_key=_earned_entry_key(cleaned_invoice),
				reseller_tenant=reseller_site,
				customer_tenant=cleaned_customer,
				invoice_number=cleaned_invoice,
				entry_type="Earned",
				currency=cleaned_currency,
				net_amount=parsed_net,
				commission_rate=rate_setting.commission_rate,
				commission_amount=earned_commission,
				occurred_on=payment_date,
				payment_reference=cleaned_ref,
			)

	def record_invoice_refund(
		self,
		*,
		invoice_number: Any,
		refund_reference: Any = "",
		refunded_on: Any = None,
		net_amount: Any = None,
	) -> CommissionEntry:
		self._require_role(PLATFORM_OPERATOR_ROLE)
		cleaned_invoice = _clean_identifier(invoice_number, "Invoice number")
		refund_date = _parse_iso_date(refunded_on, "Refund date")
		cleaned_ref = _clean_optional_text(
			refund_reference,
			"Refund reference",
			max_length=MAX_TEXT_LENGTH,
		)
		requested_net: Decimal | None = None
		if net_amount not in (None, ""):
			requested_net = _parse_exact_decimal(net_amount, "Refund net amount")
			if requested_net <= ZERO:
				raise CommissionValidationError("Refund net amount must be greater than zero.")

		with self._lock:
			earned = self._entry_store.find_earned(cleaned_invoice)
			if earned is None:
				raise CommissionEntryNotFoundError("No earned commission entry exists for this invoice.")

			default_ref = "full" if requested_net is None else f"net:{_format_decimal(requested_net)}"
			effective_ref = cleaned_ref or default_ref
			reversal_key = _reversal_entry_key(cleaned_invoice, effective_ref)
			existing = self._entry_store.find_by_key(reversal_key)
			if existing is not None:
				if requested_net is not None and -existing.net_amount != requested_net:
					raise CommissionValidationError(
						"Refund reference was already used with a different refund amount."
					)
				return existing

			prior_reversals = self._entry_store.list_reversals(cleaned_invoice)
			reversed_net = sum((-row.net_amount for row in prior_reversals), ZERO)
			reversed_commission = sum((-row.commission_amount for row in prior_reversals), ZERO)
			remaining_net = earned.net_amount - reversed_net
			remaining_commission = earned.commission_amount - reversed_commission

			if remaining_net <= ZERO or remaining_commission <= ZERO:
				raise CommissionValidationError("This invoice commission has already been reversed.")

			if requested_net is None or requested_net == remaining_net:
				refund_net = remaining_net
				refund_commission = remaining_commission
			elif requested_net > remaining_net:
				raise CommissionValidationError(
					"Refund net amount exceeds the remaining unreversed invoice net amount."
				)
			else:
				refund_net = requested_net
				calculated = (refund_net * earned.commission_rate / HUNDRED).quantize(
					CENT,
					rounding=ROUND_HALF_UP,
				)
				refund_commission = min(remaining_commission, calculated)

			return self._entry_store.save_entry(
				entry_key=reversal_key,
				reseller_tenant=earned.reseller_tenant,
				customer_tenant=earned.customer_tenant,
				invoice_number=cleaned_invoice,
				entry_type="Reversal",
				currency=earned.currency,
				net_amount=-refund_net,
				commission_rate=earned.commission_rate,
				commission_amount=-refund_commission,
				occurred_on=refund_date,
				payment_reference=cleaned_ref,
			)

	def list_commissions(
		self,
		start: object = 0,
		page_length: object = MAX_PAGE_LENGTH,
	) -> list[dict[str, str]]:
		self._require_role(RESELLER_ADMIN_ROLE)
		site = self._context.current_site()
		if not site:
			raise ResellerAccessDeniedError("You are not permitted to do this.")
		start_offset = _parse_whole(
			0 if start in (None, "") else start,
			"start",
			0,
			MAX_START_OFFSET,
		)
		limit_length = _parse_whole(
			MAX_PAGE_LENGTH if page_length in (None, "") else page_length,
			"page_length",
			1,
			MAX_PAGE_LENGTH,
		)
		entries = self._entry_store.list_for_reseller(
			site,
			start=start_offset,
			page_length=limit_length,
		)
		return [entry.to_dict() for entry in entries]


def default_commission_service() -> ResellerCommissionService:
	"""Compose `ResellerCommissionService` with active Frappe site database adapters."""
	return ResellerCommissionService(
		context=FrappeResellerCallContext(),
		link_store=DatabaseCustomerLinkStore(),
		rate_store=DatabaseCommissionRateStore(),
		entry_store=DatabaseCommissionEntryStore(),
	)


def ensure_commission_rates() -> None:
	"""Seed initial dated commission rate settings on install or migrate when the table is empty."""
	DatabaseCommissionRateStore().seed_if_empty(load_seed_commission_rates())


def _translate_and_throw(error: ResellerCommissionError) -> None:
	if isinstance(error, ResellerAccessDeniedError):
		frappe.throw(
			frappe._("You are not permitted to do this."),
			frappe.PermissionError,
		)
	if isinstance(error, InvalidPaginationError):
		frappe.throw(
			frappe._(str(error), context=TRANSLATION_CONTEXT),
			customers.InvalidInput,
		)
	if isinstance(error, CommissionEntryNotFoundError):
		frappe.throw(
			frappe._("No earned commission entry exists for this invoice.", context=TRANSLATION_CONTEXT),
			frappe.DoesNotExistError,
		)
	frappe.throw(
		frappe._(str(error), context=TRANSLATION_CONTEXT),
		frappe.ValidationError,
	)


def list_commissions_endpoint(start: object = 0, page_length: object = MAX_PAGE_LENGTH) -> list[dict]:
	try:
		return default_commission_service().list_commissions(start=start, page_length=page_length)
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return []


def set_commission_rate_endpoint(
	commission_rate: object = "",
	effective_from: object = None,
	decision_note: object = "",
) -> dict:
	try:
		record = default_commission_service().set_commission_rate(
			commission_rate,
			effective_from=effective_from,
			decision_note=decision_note,
		)
		return record.to_dict()
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return {}


def record_paid_invoice_endpoint(
	customer_tenant: object = "",
	invoice_number: object = "",
	net_amount: object = "",
	currency: object = "TRY",
	paid_on: object = None,
	payment_reference: object = "",
) -> dict | None:
	try:
		entry = default_commission_service().record_paid_invoice(
			customer_tenant=customer_tenant,
			invoice_number=invoice_number,
			net_amount=net_amount,
			currency=currency,
			paid_on=paid_on,
			payment_reference=payment_reference,
		)
		return entry.to_dict() if entry is not None else None
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return None


def record_invoice_refund_endpoint(
	invoice_number: object = "",
	refund_reference: object = "",
	refunded_on: object = None,
	net_amount: object = None,
) -> dict:
	try:
		entry = default_commission_service().record_invoice_refund(
			invoice_number=invoice_number,
			refund_reference=refund_reference,
			refunded_on=refunded_on,
			net_amount=net_amount,
		)
		return entry.to_dict()
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return {}
