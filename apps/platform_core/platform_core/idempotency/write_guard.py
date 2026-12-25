# SPDX-License-Identifier: MIT
"""Constructor-injected duplicate write request separation (CC-179, G-125).

Combines each `Idempotency-Key` with the company site, session account and operation identifier.
Stores only the first successful (2xx) response so an identical retry returns that response without
running the write a second time, while a request that reuses the same key with a different body is
rejected with HTTP 422 `IdempotencyKeyReusedError` before any object is created or changed.
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime

from platform_core.idempotency.core import (
	CONTEXT,
	DONE,
	HEADER,
	KEY_DOCTYPE,
	LOCK_SECONDS,
	PROCESSING,
	REPLAYED_HEADER,
	RESERVE_ATTEMPTS,
	RETENTION_HOURS,
	RETRY_AFTER_SECONDS,
	ROW_FIELDS,
	SERVER_LOG,
	UNSIGNED_FIELDS,
	UUID4,
	IdempotencyInProgressError,
	IdempotencyKeyMissingError,
	IdempotencyKeyReusedError,
	digest,
	key_name,
	plain_value,
)

RESPONSE_CACHE_PREFIX = "plt_idempotency_response:"


@dataclass(frozen=True, slots=True)
class WriteScope:
	"""Composite key scope binding a request key to one company, account and operation."""

	organization: str
	operation: str
	key: str
	account: str = ""

	def row_name(self) -> str:
		return key_name(
			organization=self.organization,
			account=self.account,
			endpoint=self.operation,
			key=self.key,
		)


@dataclass(frozen=True, slots=True)
class StoredResponse:
	"""Immutable snapshot of the first successful write response."""

	body: object
	status_code: int = 200


@dataclass(frozen=True, slots=True)
class WriteKeyRecord:
	"""Current reservation or finished state of one scoped idempotency key."""

	row_name: str
	attempt_id: str
	request_digest: str
	status: str
	lock_expires_at: datetime | None
	finished_at: datetime | None
	outcome: StoredResponse | None = None


class WriteClock(Protocol):
	"""Clock collaborator injected into `WriteIdempotencyService`."""

	def now(self) -> datetime: ...


class SiteClock:
	"""Production clock backed by the server's current datetime."""

	def now(self) -> datetime:
		return now_datetime()


class WriteIdempotencyStore(Protocol):
	"""Storage collaborator injected into `WriteIdempotencyService`."""

	def reserve(
		self, scope: WriteScope, request_digest: str, lock_expires_at: datetime
	) -> str | None: ...

	def read_locked(self, scope: WriteScope) -> WriteKeyRecord | None: ...

	def take_over(
		self, scope: WriteScope, request_digest: str, lock_expires_at: datetime
	) -> str: ...

	def complete(
		self,
		scope: WriteScope,
		attempt_id: str,
		outcome: StoredResponse,
		finished_at: datetime,
	) -> bool: ...

	def release(self, scope: WriteScope, attempt_id: str) -> None: ...


class InMemoryWriteIdempotencyStore:
	"""Thread-safe store for isolated trial areas and unit tests."""

	def __init__(self) -> None:
		self._guard = threading.RLock()
		self._records: dict[str, WriteKeyRecord] = {}

	def reserve(
		self, scope: WriteScope, request_digest: str, lock_expires_at: datetime
	) -> str | None:
		row_id = scope.row_name()
		with self._guard:
			if row_id in self._records:
				return None
			attempt_id = str(uuid.uuid4())
			self._records[row_id] = WriteKeyRecord(
				row_name=row_id,
				attempt_id=attempt_id,
				request_digest=request_digest,
				status=PROCESSING,
				lock_expires_at=lock_expires_at,
				finished_at=None,
				outcome=None,
			)
			return attempt_id

	def read_locked(self, scope: WriteScope) -> WriteKeyRecord | None:
		with self._guard:
			existing = self._records.get(scope.row_name())
			if existing is None:
				return None
			cloned_outcome = (
				StoredResponse(
					body=copy.deepcopy(existing.outcome.body),
					status_code=existing.outcome.status_code,
				)
				if existing.outcome is not None
				else None
			)
			return WriteKeyRecord(
				row_name=existing.row_name,
				attempt_id=existing.attempt_id,
				request_digest=existing.request_digest,
				status=existing.status,
				lock_expires_at=existing.lock_expires_at,
				finished_at=existing.finished_at,
				outcome=cloned_outcome,
			)

	def take_over(
		self, scope: WriteScope, request_digest: str, lock_expires_at: datetime
	) -> str:
		row_id = scope.row_name()
		attempt_id = str(uuid.uuid4())
		with self._guard:
			self._records[row_id] = WriteKeyRecord(
				row_name=row_id,
				attempt_id=attempt_id,
				request_digest=request_digest,
				status=PROCESSING,
				lock_expires_at=lock_expires_at,
				finished_at=None,
				outcome=None,
			)
		return attempt_id

	def complete(
		self,
		scope: WriteScope,
		attempt_id: str,
		outcome: StoredResponse,
		finished_at: datetime,
	) -> bool:
		row_id = scope.row_name()
		with self._guard:
			current = self._records.get(row_id)
			if current is None or current.attempt_id != attempt_id:
				return False
			self._records[row_id] = WriteKeyRecord(
				row_name=row_id,
				attempt_id=attempt_id,
				request_digest=current.request_digest,
				status=DONE,
				lock_expires_at=None,
				finished_at=finished_at,
				outcome=StoredResponse(
					body=copy.deepcopy(outcome.body),
					status_code=outcome.status_code,
				),
			)
			return True

	def release(self, scope: WriteScope, attempt_id: str) -> None:
		row_id = scope.row_name()
		with self._guard:
			current = self._records.get(row_id)
			if current is not None and current.attempt_id == attempt_id:
				del self._records[row_id]


class SiteWriteIdempotencyStore:
	"""Production store backed by `PLT Idempotency Key` and the site cache."""

	def __init__(
		self,
		database=None,
		cache_provider: Callable[[], object] | None = None,
	) -> None:
		self._database = database
		self._cache_provider = cache_provider

	def _db(self):
		return self._database if self._database is not None else frappe.db

	def _cache(self):
		if self._cache_provider is not None:
			return self._cache_provider()
		cache_fn = getattr(frappe, "cache", None)
		return cache_fn() if callable(cache_fn) else None

	@staticmethod
	def _cache_key(row_id: str) -> str:
		return f"{RESPONSE_CACHE_PREFIX}{row_id}"

	def _store_cached_outcome(self, row_id: str, outcome: StoredResponse) -> None:
		cache = self._cache()
		if cache is None:
			return
		serialized = json.dumps(
			{"status_code": outcome.status_code, "body": outcome.body},
			sort_keys=True,
			separators=(",", ":"),
			ensure_ascii=False,
			default=plain_value,
		)
		cache.set_value(
			self._cache_key(row_id),
			serialized,
			expires_in_sec=RETENTION_HOURS * 3600,
		)

	def _read_cached_outcome(self, row_id: str, fallback_status: int) -> StoredResponse | None:
		cache = self._cache()
		if cache is None:
			return None
		cached_text = cache.get_value(self._cache_key(row_id))
		if not isinstance(cached_text, str):
			return None
		parsed_entry = json.loads(cached_text)
		if not isinstance(parsed_entry, dict) or "body" not in parsed_entry:
			return None
		return StoredResponse(
			body=parsed_entry["body"],
			status_code=int(parsed_entry.get("status_code") or fallback_status or 200),
		)

	def _delete_cached_outcome(self, row_id: str) -> None:
		cache = self._cache()
		if cache is not None:
			cache.delete_value(self._cache_key(row_id))

	def reserve(
		self, scope: WriteScope, request_digest: str, lock_expires_at: datetime
	) -> str | None:
		row_id = scope.row_name()
		attempt_id = str(uuid.uuid4())
		moment = now_datetime()
		database = self._db()
		table = frappe.qb.DocType(KEY_DOCTYPE)
		query = (
			frappe.qb.into(table)
			.columns(
				"name",
				"creation",
				"modified",
				"owner",
				"modified_by",
				"docstatus",
				"organization",
				"account",
				"endpoint",
				"idempotency_key",
				"request_digest",
				"attempt_id",
				"status",
				"lock_expires_at",
				"response_status",
			)
			.insert(
				row_id,
				moment,
				moment,
				scope.account,
				scope.account,
				0,
				scope.organization,
				scope.account,
				scope.operation,
				scope.key,
				request_digest,
				attempt_id,
				PROCESSING,
				lock_expires_at,
				0,
			)
		)
		try:
			query.run()
		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			database.rollback()
			_throw_in_progress()
		except Exception as error:
			if database.is_duplicate_entry(error):
				return None
			raise
		database.commit()
		return attempt_id

	def read_locked(self, scope: WriteScope) -> WriteKeyRecord | None:
		database = self._db()
		filters = {
			"organization": scope.organization,
			"account": scope.account,
			"endpoint": scope.operation,
			"idempotency_key": scope.key,
		}
		try:
			row = database.get_value(KEY_DOCTYPE, filters, ROW_FIELDS, as_dict=True, for_update=True)
		except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
			database.rollback()
			_throw_in_progress()
		if row is None:
			return None
		stored_outcome = (
			self._read_cached_outcome(row.name, int(row.response_status or 200))
			if row.status == DONE
			else None
		)
		return WriteKeyRecord(
			row_name=row.name,
			attempt_id=row.attempt_id,
			request_digest=row.request_digest,
			status=row.status,
			lock_expires_at=row.lock_expires_at,
			finished_at=row.finished_at,
			outcome=stored_outcome,
		)

	def take_over(
		self, scope: WriteScope, request_digest: str, lock_expires_at: datetime
	) -> str:
		row_id = scope.row_name()
		attempt_id = str(uuid.uuid4())
		database = self._db()
		table = frappe.qb.DocType(KEY_DOCTYPE)
		(
			frappe.qb.update(table)
			.set(table.attempt_id, attempt_id)
			.set(table.status, PROCESSING)
			.set(table.request_digest, request_digest)
			.set(table.lock_expires_at, lock_expires_at)
			.set(table.result_doctype, None)
			.set(table.result_name, None)
			.set(table.response_status, 0)
			.set(table.finished_at, None)
			.where(table.name == row_id)
			.run()
		)
		self._delete_cached_outcome(row_id)
		database.commit()
		return attempt_id

	def complete(
		self,
		scope: WriteScope,
		attempt_id: str,
		outcome: StoredResponse,
		finished_at: datetime,
	) -> bool:
		row_id = scope.row_name()
		database = self._db()
		owner = database.get_value(KEY_DOCTYPE, row_id, "attempt_id", for_update=True)
		if owner != attempt_id:
			return False
		self._store_cached_outcome(row_id, outcome)
		database.set_value(
			KEY_DOCTYPE,
			row_id,
			{
				"status": DONE,
				"lock_expires_at": None,
				"response_status": outcome.status_code,
				"finished_at": finished_at,
			},
			update_modified=False,
		)
		return True

	def release(self, scope: WriteScope, attempt_id: str) -> None:
		row_id = scope.row_name()
		database = self._db()
		try:
			database.rollback()
			owner = database.get_value(KEY_DOCTYPE, row_id, "attempt_id")
			if owner == attempt_id:
				self._delete_cached_outcome(row_id)
			database.delete(KEY_DOCTYPE, {"name": row_id, "attempt_id": attempt_id})
			database.commit()
		except Exception as error:
			logger_fn = getattr(frappe, "logger", None)
			if callable(logger_fn):
				logger_fn(SERVER_LOG, allow_site=False).warning(
					"Idempotency key cleanup failed: %s", type(error).__name__
				)


class WriteIdempotencyService:
	"""Separate duplicate write requests using constructor-injected store and clock."""

	def __init__(
		self,
		store: WriteIdempotencyStore,
		clock: WriteClock,
		*,
		lock_seconds: int = LOCK_SECONDS,
		retention_hours: int = RETENTION_HOURS,
	) -> None:
		if store is None or clock is None:
			raise TypeError("WriteIdempotencyService requires both a store and a clock.")
		self._store = store
		self._clock = clock
		self._lock_seconds = lock_seconds
		self._retention_hours = retention_hours

	def execute(
		self,
		*,
		organization: str,
		account: str,
		operation: str,
		key: str | None,
		payload: Mapping[str, object],
		action: Callable[[], object],
	) -> object:
		"""Run `action` once for `(organization, account, operation, key)` or replay the stored response."""
		if not isinstance(key, str) or not UUID4.fullmatch(key):
			frappe.throw(
				frappe._("Something went wrong. Reload the page.", context=CONTEXT),
				IdempotencyKeyMissingError,
			)
		if not isinstance(organization, str) or not organization.strip():
			frappe.throw(frappe._("Not permitted"), frappe.PermissionError)
		if not isinstance(operation, str) or not operation.strip():
			raise ValueError("Write operation identifier is required.")

		request_digest = digest(dict(payload))
		scope = WriteScope(
			organization=organization,
			operation=operation,
			key=key,
			account=account,
		)
		claimed = self._claim(scope, request_digest)
		if isinstance(claimed, StoredResponse):
			return _apply_replayed_response(claimed)

		attempt_id = claimed
		try:
			response_body = action()
			status_code = current_response_status()
			if not (200 <= status_code < 300):
				self._store.release(scope, attempt_id)
				return response_body
			stored_outcome = StoredResponse(
				body=copy.deepcopy(response_body),
				status_code=status_code,
			)
			if not self._store.complete(scope, attempt_id, stored_outcome, self._clock.now()):
				_throw_in_progress()
		except BaseException:
			self._store.release(scope, attempt_id)
			raise
		return response_body

	def _claim(self, scope: WriteScope, request_digest: str) -> str | StoredResponse:
		for _attempt_index in range(RESERVE_ATTEMPTS):
			current_time = self._clock.now()
			lock_expires_at = add_to_date(current_time, seconds=self._lock_seconds)
			reserved_attempt = self._store.reserve(scope, request_digest, lock_expires_at)
			if reserved_attempt is not None:
				return reserved_attempt

			record = self._store.read_locked(scope)
			if record is None:
				continue
			if self._is_expired(record, current_time):
				return self._store.take_over(scope, request_digest, lock_expires_at)
			if record.request_digest != request_digest:
				frappe.throw(
					frappe._(
						"This action was sent with different details. Reload the page and try again.",
						context=CONTEXT,
					),
					IdempotencyKeyReusedError,
				)
			if record.status == DONE:
				if record.outcome is None:
					_throw_in_progress()
				return record.outcome
			if record.lock_expires_at is not None and get_datetime(record.lock_expires_at) > current_time:
				_throw_in_progress()
			return self._store.take_over(scope, request_digest, lock_expires_at)
		_throw_in_progress()

	def _is_expired(self, record: WriteKeyRecord, current_time: datetime) -> bool:
		cutoff = add_to_date(current_time, hours=-self._retention_hours)
		return (
			record.status == DONE
			and record.finished_at is not None
			and get_datetime(record.finished_at) < cutoff
		)


def _response_container() -> dict | None:
	local_state = getattr(frappe, "local", None)
	local_response = getattr(local_state, "response", None) if local_state is not None else None
	if isinstance(local_response, dict):
		return local_response
	top_response = getattr(frappe, "response", None)
	return top_response if isinstance(top_response, dict) else None


def _response_headers():
	local_state = getattr(frappe, "local", None)
	return getattr(local_state, "response_headers", None) if local_state is not None else None


def current_response_status() -> int:
	container = _response_container()
	if container is None:
		return 200
	return int(container.get("http_status_code") or 200)


def _apply_replayed_response(outcome: StoredResponse) -> object:
	container = _response_container()
	if container is not None and outcome.status_code != 200:
		container["http_status_code"] = outcome.status_code
	headers = _response_headers()
	if headers is not None:
		headers[REPLAYED_HEADER] = "true"
	return copy.deepcopy(outcome.body)


def _throw_in_progress():
	headers = _response_headers()
	if headers is not None:
		headers["Retry-After"] = str(RETRY_AFTER_SECONDS)
	frappe.throw(frappe._("Processing", context=CONTEXT), IdempotencyInProgressError)


def has_idempotency_header() -> bool:
	"""True when the incoming HTTP request explicitly carries an `Idempotency-Key` header."""
	local_state = getattr(frappe, "local", None)
	request = getattr(local_state, "request", None) if local_state is not None else None
	headers = getattr(request, "headers", None) if request is not None else None
	return bool(headers is not None and HEADER in headers)


def read_idempotency_header() -> str | None:
	"""Read the `Idempotency-Key` header value from the active HTTP request."""
	local_state = getattr(frappe, "local", None)
	request = getattr(local_state, "request", None) if local_state is not None else None
	headers = getattr(request, "headers", None) if request is not None else None
	return headers.get(HEADER) if headers is not None else None


def merged_request_payload(explicit_fields: Mapping[str, object]) -> dict[str, object]:
	"""Merge HTTP form fields with normalized endpoint arguments, excluding unsigned fields."""
	local_state = getattr(frappe, "local", None)
	form_fields = getattr(local_state, "form_dict", None) if local_state is not None else None
	if not isinstance(form_fields, Mapping):
		form_fields = getattr(frappe, "form_dict", None)
	combined: dict[str, object] = {}
	if isinstance(form_fields, Mapping):
		for field_name, field_value in form_fields.items():
			if field_name not in UNSIGNED_FIELDS:
				combined[str(field_name)] = field_value
	for field_name, field_value in explicit_fields.items():
		if field_name not in UNSIGNED_FIELDS:
			combined[str(field_name)] = field_value
	return combined


def site_write_idempotency_service() -> WriteIdempotencyService:
	"""Build the production write idempotency service for the active site."""
	return WriteIdempotencyService(
		store=SiteWriteIdempotencyStore(),
		clock=SiteClock(),
	)
