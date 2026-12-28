# SPDX-License-Identifier: MIT
"""Reseller commission rules, records, ports and input parsing (CC-P340, CC-P500).

This module holds the pure parts of `platform_core.reseller.commissions`: constants, domain errors,
immutable records, store ports, input parsers and the seed loader. It does not touch Frappe.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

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
