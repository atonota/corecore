# SPDX-License-Identifier: MIT
"""Subscription refunds bound to their original payment number.

Part of `platform_core.subscription` (CC-P505). Import the names from that module.
"""

# ruff: noqa: F821
# platform_core.subscription runs this file in its own namespace. Names that this file does not
# define or import come from subscription.py or from an earlier part in its _PARTS order.

import threading
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Protocol
from uuid import uuid4

import frappe


class UnknownPaymentError(ValueError):
	"""The refund names no original subscription payment of this book (CC-171)."""


class RefundExceedsRemainingError(ValueError):
	"""The refund is larger than what is left of the original payment (CC-171)."""


def _exact_amount(raw, *, allow_zero: bool = False) -> Decimal:
	"""Read an amount as an exact Decimal with at most two fraction digits.

	A float or a bool is refused: 0.1 has no exact binary value, and True is not money.
	"""
	if isinstance(raw, bool) or not isinstance(raw, (str, int, Decimal)):
		raise ValueError("an amount must be decimal text, an integer or a Decimal")
	try:
		amount = Decimal(raw.strip() if isinstance(raw, str) else raw)
	except InvalidOperation:
		raise ValueError("an amount must be a decimal number") from None
	if not amount.is_finite():
		raise ValueError("an amount must be a finite number")
	if amount != amount.quantize(_CENT):
		raise ValueError("an amount has at most two fraction digits")
	if amount < 0 or (amount == 0 and not allow_zero):
		raise ValueError("an amount must be positive")
	return amount.quantize(_CENT)


SUBSCRIPTION_REFUND_DOCTYPE = "PLT Subscription Refund"


def _clean_subscription_refund_key(raw_key: str | None) -> str | None:
	if raw_key is None:
		return None
	if not isinstance(raw_key, str):
		raise ValueError("idempotency_key must be non-empty text")
	cleaned = raw_key.strip()
	if not cleaned or len(cleaned) > 140:
		raise ValueError("idempotency_key must be non-empty text")
	return cleaned


def _subscription_refund_row_name(refund_key: str) -> str:
	return sha256(refund_key.encode("utf-8")).hexdigest()


def _read_row_field(container: object, field_name: str) -> object:
	if isinstance(container, Mapping):
		return container.get(field_name)
	return getattr(container, field_name, None)


def _is_duplicate_db_error(runtime: object, error: BaseException) -> bool:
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


class SubscriptionRefundStore(Protocol):
	"""Persistence port for subscription payment refunds."""

	def list_amounts(self, payment_number: str) -> Sequence[Decimal]: ...

	def count(self, payment_number: str | None = None) -> int: ...

	def record_refund(
		self,
		*,
		payment_number: str,
		refund_amount: Decimal,
		paid_amount: Decimal,
		idempotency_key: str | None = None,
	) -> dict[str, str]: ...


class InMemorySubscriptionRefundStore:
	"""In-memory subscription refund store strictly for unit tests."""

	def __init__(self) -> None:
		self._amounts_by_payment: dict[str, list[Decimal]] = {}
		self._by_key: dict[str, tuple[str, Decimal, Decimal]] = {}
		self._lock = threading.RLock()

	def list_amounts(self, payment_number: str) -> Sequence[Decimal]:
		with self._lock:
			return tuple(self._amounts_by_payment.get(payment_number, ()))

	def count(self, payment_number: str | None = None) -> int:
		with self._lock:
			if payment_number is not None:
				return len(self._amounts_by_payment.get(payment_number, ()))
			return sum(len(entries) for entries in self._amounts_by_payment.values())

	def record_refund(
		self,
		*,
		payment_number: str,
		refund_amount: Decimal,
		paid_amount: Decimal,
		idempotency_key: str | None = None,
	) -> dict[str, str]:
		cleaned_key = _clean_subscription_refund_key(idempotency_key)
		with self._lock:
			if cleaned_key is not None and cleaned_key in self._by_key:
				stored_payment, stored_amount, stored_remaining = self._by_key[cleaned_key]
				if stored_payment != payment_number or stored_amount != refund_amount:
					raise ValueError("this idempotency key was used for another subscription refund")
				return {
					"payment_number": payment_number,
					"refunded": f"{stored_amount:.2f}",
					"remaining": f"{stored_remaining:.2f}",
				}
			left = paid_amount - sum(self._amounts_by_payment.get(payment_number, ()), Decimal("0.00"))
			if refund_amount > left:
				raise RefundExceedsRemainingError(
					f"the refund is larger than the remaining amount {left:.2f}"
				)
			remaining_after = left - refund_amount
			self._amounts_by_payment.setdefault(payment_number, []).append(refund_amount)
			effective_key = cleaned_key if cleaned_key is not None else uuid4().hex
			self._by_key[effective_key] = (payment_number, refund_amount, remaining_after)
			return {
				"payment_number": payment_number,
				"refunded": f"{refund_amount:.2f}",
				"remaining": f"{remaining_after:.2f}",
			}


class DatabaseSubscriptionRefundStore:
	"""Site-database store writing immutable `PLT Subscription Refund` records."""

	def __init__(self, runtime: object = None) -> None:
		self._runtime = runtime
		self._lock = threading.RLock()

	def _active_runtime(self):
		if self._runtime is not None:
			active = self._runtime
		else:
			import sys

			active = sys.modules.get("frappe", frappe)
		database = getattr(active, "db", None)
		if (
			database is None
			or not callable(getattr(database, "get_value", None))
			or not callable(getattr(database, "get_all", None))
			or not callable(getattr(active, "get_doc", None))
		):
			raise RuntimeError(
				"DatabaseSubscriptionRefundStore requires an active Frappe site database."
			)
		return active

	@staticmethod
	def _commit_if_active(active: object) -> None:
		flags = getattr(active, "flags", None)
		if any(getattr(flags, flag, False) for flag in _MAINTENANCE_FLAGS):
			return
		commit_fn = getattr(getattr(active, "db", None), "commit", None)
		if callable(commit_fn):
			commit_fn()

	def list_amounts(self, payment_number: str) -> Sequence[Decimal]:
		active = self._active_runtime()
		rows = active.db.get_all(
			SUBSCRIPTION_REFUND_DOCTYPE,
			filters={"payment_number": payment_number},
			fields=["refund_amount"],
			order_by="creation asc",
		)
		return tuple(
			_exact_amount(str(_read_row_field(row, "refund_amount")))
			for row in rows
			if _read_row_field(row, "refund_amount") is not None
		)

	def count(self, payment_number: str | None = None) -> int:
		active = self._active_runtime()
		query_filters = {"payment_number": payment_number} if payment_number is not None else None
		return int(active.db.count(SUBSCRIPTION_REFUND_DOCTYPE, query_filters))

	def _find_by_key(self, active: object, cleaned_key: str) -> tuple[str, Decimal, Decimal] | None:
		stored_row = active.db.get_value(
			SUBSCRIPTION_REFUND_DOCTYPE,
			_subscription_refund_row_name(cleaned_key),
			["payment_number", "refund_amount", "remaining_amount"],
			as_dict=True,
		)
		if not stored_row:
			return None
		stored_payment = str(_read_row_field(stored_row, "payment_number") or "")
		stored_amount = _exact_amount(str(_read_row_field(stored_row, "refund_amount")))
		stored_remaining = _exact_amount(
			str(_read_row_field(stored_row, "remaining_amount")),
			allow_zero=True,
		)
		return stored_payment, stored_amount, stored_remaining

	def record_refund(
		self,
		*,
		payment_number: str,
		refund_amount: Decimal,
		paid_amount: Decimal,
		idempotency_key: str | None = None,
	) -> dict[str, str]:
		cleaned_key = _clean_subscription_refund_key(idempotency_key)
		with self._lock:
			active = self._active_runtime()
			if cleaned_key is not None:
				existing = self._find_by_key(active, cleaned_key)
				if existing is not None:
					stored_payment, stored_amount, stored_remaining = existing
					if stored_payment != payment_number or stored_amount != refund_amount:
						raise ValueError("this idempotency key was used for another subscription refund")
					return {
						"payment_number": payment_number,
						"refunded": f"{stored_amount:.2f}",
						"remaining": f"{stored_remaining:.2f}",
					}
			try:
				locked_rows = active.db.get_all(
					SUBSCRIPTION_REFUND_DOCTYPE,
					filters={"payment_number": payment_number},
					fields=["refund_amount"],
					order_by="creation asc",
					for_update=True,
				)
			except TypeError:
				locked_rows = active.db.get_all(
					SUBSCRIPTION_REFUND_DOCTYPE,
					filters={"payment_number": payment_number},
					fields=["refund_amount"],
					order_by="creation asc",
				)
			already_refunded = sum(
				(
					_exact_amount(str(_read_row_field(row, "refund_amount")))
					for row in locked_rows
					if _read_row_field(row, "refund_amount") is not None
				),
				Decimal("0.00"),
			)
			left = paid_amount - already_refunded
			if refund_amount > left:
				raise RefundExceedsRemainingError(
					f"the refund is larger than the remaining amount {left:.2f}"
				)
			remaining_after = left - refund_amount
			effective_key = cleaned_key if cleaned_key is not None else uuid4().hex
			row_name = _subscription_refund_row_name(effective_key)
			document = active.get_doc(
				{
					"doctype": SUBSCRIPTION_REFUND_DOCTYPE,
					"name": row_name,
					"refund_key": effective_key,
					"payment_number": payment_number,
					"refund_amount": f"{refund_amount:.2f}",
					"remaining_amount": f"{remaining_after:.2f}",
				}
			)
			try:
				document.db_insert()
			except Exception as error:
				if cleaned_key is None or not _is_duplicate_db_error(active, error):
					raise
				winner = self._find_by_key(active, cleaned_key)
				if winner is None:
					raise
				stored_payment, stored_amount, stored_remaining = winner
				if stored_payment != payment_number or stored_amount != refund_amount:
					raise ValueError(
						"this idempotency key was used for another subscription refund"
					) from None
				return {
					"payment_number": payment_number,
					"refunded": f"{stored_amount:.2f}",
					"remaining": f"{stored_remaining:.2f}",
				}
			self._commit_if_active(active)
			return {
				"payment_number": payment_number,
				"refunded": f"{refund_amount:.2f}",
				"remaining": f"{remaining_after:.2f}",
			}


class SubscriptionRefunds:
	"""Refunds of subscription payments, each bound to its original payment number (CC-171, CC-P175).

	`payments` maps an original payment number to its paid amount. The caller loads it from
	the trusted payment source, for example the Press payment record. `store` persists the
	refunded amounts by payment number in the site database (`PLT Subscription Refund`) by
	default; pass `InMemorySubscriptionRefundStore` only in unit tests.
	The book only tracks what is left to refund. Sales and accounting entries stay with the
	accounting add-on. A refund never takes the remaining amount below zero.
	"""

	def __init__(
		self,
		payments: Mapping[str, object],
		store: SubscriptionRefundStore | None = None,
	) -> None:
		if store is not None and not all(
			callable(getattr(store, method_name, None))
			for method_name in ("list_amounts", "count", "record_refund")
		):
			raise TypeError("SubscriptionRefunds requires a valid SubscriptionRefundStore.")
		self._paid = {
			str(number): _exact_amount(amount, allow_zero=True) for number, amount in payments.items()
		}
		self._store: SubscriptionRefundStore = (
			DatabaseSubscriptionRefundStore() if store is None else store
		)
		# The remaining check and the write are one step inside this process.
		self._lock = threading.RLock()

	def __len__(self) -> int:
		return self._store.count()

	def count(self, payment_number: str | None = None) -> int:
		if payment_number is not None:
			self._paid_amount(payment_number)
		return self._store.count(payment_number)

	def _paid_amount(self, payment_number: str) -> Decimal:
		paid = self._paid.get(payment_number) if isinstance(payment_number, str) else None
		if paid is None:
			raise UnknownPaymentError("the refund must name a known original payment number")
		return paid

	def remaining(self, payment_number: str) -> Decimal:
		"""Original amount minus every recorded refund of that payment."""
		paid = self._paid_amount(payment_number)
		with self._lock:
			return paid - sum(self._store.list_amounts(payment_number), Decimal("0.00"))

	def refund(
		self,
		payment_number: str,
		amount,
		*,
		idempotency_key: str | None = None,
	) -> dict[str, str]:
		"""Record a refund on its original payment and return the exact remaining amount."""
		refund_amount = _exact_amount(amount)
		paid = self._paid_amount(payment_number)
		with self._lock:
			return self._store.record_refund(
				payment_number=payment_number,
				refund_amount=refund_amount,
				paid_amount=paid,
				idempotency_key=idempotency_key,
			)
