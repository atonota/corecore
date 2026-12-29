# SPDX-License-Identifier: MIT
"""Reseller commission caller contexts and store adapters (CC-P340, CC-P500).

In-memory adapters serve isolated unit tests. Database adapters read and write the
`PLT Reseller Customer Link`, `PLT Reseller Commission Rate` and `PLT Reseller Commission Entry`
records of the active Frappe site.
"""

from __future__ import annotations

import copy
import hashlib
import threading
import uuid
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

import frappe

from platform_core.reseller.commission_model import (
	ENTRY_DOCTYPE,
	LINK_DOCTYPE,
	MAX_NOTE_LENGTH,
	RATE_DOCTYPE,
	CommissionEntry,
	CommissionRateSetting,
	_clean_optional_text,
	_earned_entry_key,
	_format_decimal,
	_parse_exact_decimal,
)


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
