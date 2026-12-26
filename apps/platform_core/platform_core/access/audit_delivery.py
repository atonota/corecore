# SPDX-License-Identifier: MIT
"""Ordered, at-least-once delivery and SHA-256 chain verification of audit history records (CC-P227).

`AuditDelivery` exports every audit document type declared by `platform_core.audit_history` in strict
`(creation, doctype, name)` order. Each exported event carries the SHA-256 `digest` of the preceding
event in `previous_digest` (64 lowercase hex zeros for the first event) and its own `digest`.

Collaborating services (`AuditRecordSource`, `AuditCursorStore` and `AuditChainVerifier`) are
injected through constructors so delivery and hand-started verification stay isolated per site.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from platform_core.audit_history import AuditHistory

BATCH_SIZE = 10
GENESIS_DIGEST = "0" * 64
DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")
TRANSLATION_CONTEXT = "platform_core.access"

DEFAULT_FIELDS: tuple[str, ...] = ("name", "creation")
DOCTYPE_FIELDS: Mapping[str, tuple[str, ...]] = {
	"Activity Log": ("name", "creation", "reference_doctype", "status", "subject"),
	"Access Log": ("name", "creation", "export_from", "file_type", "report_name", "method"),
	"Permission Log": ("name", "creation", "for_doctype", "status"),
	"Version": ("name", "creation", "ref_doctype"),
	"PLT Role Change": ("name", "creation", "organization", "site", "added_roles", "removed_roles"),
	"PLT AI Action Log": (
		"name",
		"creation",
		"stage",
		"tool",
		"tool_class",
		"target_doctype",
		"decision",
		"result",
	),
	"PLT Terms Acceptance": (
		"name",
		"creation",
		"terms_id",
		"terms_version",
		"shown_locale",
		"accepted_at",
	),
}
FIELDS = DOCTYPE_FIELDS["Permission Log"]


@dataclass(frozen=True, slots=True)
class AuditCheckpoint:
	"""Last confirmed exported audit record and chain head of one company site."""

	creation: str
	doctype: str
	name: str
	sequence: int
	digest: str


@dataclass(frozen=True, slots=True)
class StoredChainLine:
	"""One line read from the site's local delivery chain ledger."""

	line_index: int
	event: dict[str, Any] | None


def _normalize_cell(raw_value: Any) -> str | int | bool | None:
	if raw_value is None or isinstance(raw_value, (bool, int)):
		return raw_value
	return str(raw_value)


def _translate_site_message(site: Any, message: str) -> str:
	translator = getattr(site, "_", None)
	if not callable(translator):
		return message
	try:
		return translator(message, context=TRANSLATION_CONTEXT)
	except TypeError:
		return translator(message)


def _raise_permission_error(site: Any, message: str) -> None:
	translated = _translate_site_message(site, message)
	exc_type = getattr(site, "PermissionError", PermissionError)
	if not isinstance(exc_type, type) or not issubclass(exc_type, BaseException):
		exc_type = PermissionError
	throw_fn = getattr(site, "throw", None)
	if callable(throw_fn):
		throw_fn(translated, exc_type)
	raise exc_type(translated)


def _raise_invalid_input(site: Any, message: str) -> None:
	translated = _translate_site_message(site, message)
	try:
		from platform_core.access.permission_log import InvalidInput

		default_exc: type[BaseException] = InvalidInput
	except Exception:
		default_exc = getattr(site, "ValidationError", ValueError)
	is_exception = isinstance(default_exc, type) and issubclass(default_exc, BaseException)
	exc_type = default_exc if is_exception else ValueError
	throw_fn = getattr(site, "throw", None)
	if callable(throw_fn):
		throw_fn(translated, exc_type)
	raise exc_type(translated)


def compute_event_digest(event_payload: Mapping[str, Any]) -> str:
	"""Compute the deterministic SHA-256 hex digest of an exported audit event."""
	without_digest = {
		field_name: field_value
		for field_name, field_value in event_payload.items()
		if field_name != "digest"
	}
	canonical = json.dumps(without_digest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
	return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditCursorStore:
	"""Persists the delivery checkpoint and append-only chain manifest in the site's private folder."""

	def __init__(self, cursor_path: Path, chain_path: Path | None = None) -> None:
		self.cursor_path = cursor_path
		default_chain = cursor_path.with_name("audit_delivery_chain.jsonl")
		self.chain_path = default_chain if chain_path is None else chain_path

	@classmethod
	def for_site(cls, site: Any) -> AuditCursorStore:
		cursor_path = Path(site.get_site_path("private", "audit_delivery.json"))
		chain_path = Path(site.get_site_path("private", "audit_delivery_chain.jsonl"))
		return cls(cursor_path=cursor_path, chain_path=chain_path)

	def read_checkpoint(self) -> AuditCheckpoint | None:
		if not self.cursor_path.exists():
			return None
		stored = json.loads(self.cursor_path.read_text(encoding="utf-8"))
		if isinstance(stored, list) and len(stored) == 2:
			return AuditCheckpoint(
				creation=str(stored[0]),
				doctype="Permission Log",
				name=str(stored[1]),
				sequence=0,
				digest=GENESIS_DIGEST,
			)
		if isinstance(stored, Mapping):
			return AuditCheckpoint(
				creation=str(stored["creation"]),
				doctype=str(stored["doctype"]),
				name=str(stored["name"]),
				sequence=int(stored["sequence"]),
				digest=str(stored["digest"]),
			)
		raise ValueError("Invalid audit delivery checkpoint format.")

	def read_chain_lines(self) -> list[StoredChainLine]:
		if not self.chain_path.exists():
			return []
		raw_lines = self.chain_path.read_text(encoding="utf-8").splitlines()
		entries: list[StoredChainLine] = []
		for raw_line in raw_lines:
			stripped = raw_line.strip()
			if not stripped:
				continue
			try:
				parsed = json.loads(stripped)
			except ValueError:
				entries.append(StoredChainLine(line_index=len(entries), event=None))
				continue
			entries.append(
				StoredChainLine(
					line_index=len(entries),
					event=dict(parsed) if isinstance(parsed, Mapping) else None,
				)
			)
		return entries

	def record_delivered(self, event_payload: Mapping[str, Any]) -> None:
		self.chain_path.parent.mkdir(parents=True, exist_ok=True)
		existing_lines = self.read_chain_lines()
		already_recorded = (
			bool(existing_lines)
			and existing_lines[-1].event is not None
			and existing_lines[-1].event.get("sequence") == event_payload["sequence"]
			and existing_lines[-1].event.get("digest") == event_payload["digest"]
		)
		if not already_recorded:
			serialized_line = json.dumps(
				dict(event_payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")
			) + "\n"
			fd = os.open(str(self.chain_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
			try:
				os.write(fd, serialized_line.encode("utf-8"))
				os.fsync(fd)
			finally:
				os.close(fd)

		checkpoint_payload = {
			"creation": str(event_payload["creation"]),
			"doctype": str(event_payload["doctype"]),
			"name": str(event_payload["name"]),
			"sequence": int(event_payload["sequence"]),
			"digest": str(event_payload["digest"]),
		}
		pending_cursor = self.cursor_path.with_suffix(".tmp")
		pending_cursor.parent.mkdir(parents=True, exist_ok=True)
		pending_cursor.write_text(
			json.dumps(checkpoint_payload, ensure_ascii=False, sort_keys=True),
			encoding="utf-8",
		)
		pending_cursor.replace(self.cursor_path)


class AuditRecordSource:
	"""Reads allowlisted structural fields across all audit history types of one company site."""

	def __init__(self, site: Any, *, audit_history: AuditHistory | None = None) -> None:
		self.site = site
		self._audit_history = AuditHistory.for_runtime(site) if audit_history is None else audit_history

	def audit_doctypes(self) -> tuple[str, ...]:
		return tuple(sorted(self._audit_history.audit_doctypes()))

	def fields_for(self, doctype: str) -> tuple[str, ...]:
		return DOCTYPE_FIELDS.get(doctype, DEFAULT_FIELDS)

	def require_read_permissions(self) -> None:
		for doctype in self.audit_doctypes():
			if not self.site.has_permission(doctype, "read"):
				_raise_permission_error(self.site, "No permission to read this document type.")

	def _query_doctype(self, doctype: str, filters: dict[str, Any], limit: int) -> list[dict[str, Any]]:
		if limit <= 0:
			return []
		fields = self.fields_for(doctype)
		rows = self.site.get_list(
			doctype,
			fields=list(fields),
			filters=filters,
			order_by="creation asc, name asc",
			limit=limit,
		)
		normalized_rows: list[dict[str, Any]] = []
		for row in rows:
			record_entry: dict[str, Any] = {
				"doctype": doctype,
				"name": str(row["name"]),
				"creation": str(row["creation"]),
			}
			for field_name in fields:
				if field_name not in ("name", "creation"):
					record_entry[field_name] = _normalize_cell(row.get(field_name))
			normalized_rows.append(record_entry)
		return normalized_rows

	def _pending_for_doctype(
		self, doctype: str, checkpoint: AuditCheckpoint | None, limit: int
	) -> list[dict[str, Any]]:
		if checkpoint is None:
			return self._query_doctype(doctype, {}, limit)
		if doctype < checkpoint.doctype:
			return self._query_doctype(doctype, {"creation": [">", checkpoint.creation]}, limit)
		if doctype == checkpoint.doctype:
			same_moment = self._query_doctype(
				doctype,
				{"creation": ["=", checkpoint.creation], "name": [">", checkpoint.name]},
				limit,
			)
			if len(same_moment) < limit:
				same_moment.extend(
					self._query_doctype(
						doctype, {"creation": [">", checkpoint.creation]}, limit - len(same_moment)
					)
				)
			return same_moment
		same_moment_later_type = self._query_doctype(
			doctype, {"creation": ["=", checkpoint.creation]}, limit
		)
		if len(same_moment_later_type) < limit:
			same_moment_later_type.extend(
				self._query_doctype(
					doctype,
					{"creation": [">", checkpoint.creation]},
					limit - len(same_moment_later_type),
				)
			)
		return same_moment_later_type

	def pending_batch(
		self, checkpoint: AuditCheckpoint | None, *, limit: int = BATCH_SIZE
	) -> list[dict[str, Any]]:
		if limit <= 0:
			return []
		candidates: list[dict[str, Any]] = []
		for doctype in self.audit_doctypes():
			candidates.extend(self._pending_for_doctype(doctype, checkpoint, limit))
		candidates.sort(key=lambda entry: (entry["creation"], entry["doctype"], entry["name"]))
		return candidates[:limit]

	def read_records(self, total_count: int) -> list[dict[str, Any]]:
		collected: list[dict[str, Any]] = []
		rolling_checkpoint: AuditCheckpoint | None = None
		while len(collected) < total_count:
			step_limit = min(BATCH_SIZE, total_count - len(collected))
			batch = self.pending_batch(rolling_checkpoint, limit=step_limit)
			if not batch:
				break
			collected.extend(batch)
			tail = batch[-1]
			rolling_checkpoint = AuditCheckpoint(
				creation=tail["creation"],
				doctype=tail["doctype"],
				name=tail["name"],
				sequence=len(collected),
				digest=GENESIS_DIGEST,
			)
		return collected


def _break_report(
	*,
	checked: int,
	head_digest: str,
	index: int,
	sequence: int,
	doctype: str | None,
	name: str | None,
	reason: str,
	expected_digest: str | None,
	actual_digest: str | None,
) -> dict[str, Any]:
	return {
		"valid": False,
		"checked": checked,
		"head_digest": head_digest,
		"broken_at": {
			"index": index,
			"sequence": sequence,
			"doctype": doctype,
			"name": name,
			"reason": reason,
			"expected_digest": expected_digest,
			"actual_digest": actual_digest,
		},
	}


def _optional_text(mapping: Mapping[str, Any] | None, key: str) -> str | None:
	if not isinstance(mapping, Mapping):
		return None
	raw_value = mapping.get(key)
	return raw_value if isinstance(raw_value, str) else None


class AuditChainVerifier:
	"""Verifies the SHA-256 hash chain of exported audit events and cross-checks site history."""

	def __init__(
		self,
		record_source: AuditRecordSource | None = None,
		cursor_store: AuditCursorStore | None = None,
		*,
		invalid_input_handler: Callable[[str], None] | None = None,
	) -> None:
		self._record_source = record_source
		self._cursor_store = cursor_store
		self._invalid_input_handler = invalid_input_handler

	def _reject_input(self, message: str) -> None:
		if self._invalid_input_handler is not None:
			self._invalid_input_handler(message)
		if self._record_source is not None:
			_raise_invalid_input(self._record_source.site, message)
		raise ValueError(message)

	def verify(self, events: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
		if self._record_source is not None:
			self._record_source.require_read_permissions()
		if events is None:
			return self._verify_site_chain()
		if isinstance(events, (str, bytes)) or not isinstance(events, Sequence):
			self._reject_input("events must be a list of audit event objects.")
		return self._verify_supplied_events(events)

	def _verify_event_link(
		self,
		candidate_event: Mapping[str, Any] | None,
		*,
		record_index: int,
		expected_sequence: int,
		expected_previous: str,
		head_digest: str,
	) -> tuple[str | None, dict[str, Any] | None]:
		if not isinstance(candidate_event, Mapping):
			return None, _break_report(
				checked=record_index,
				head_digest=head_digest,
				index=record_index,
				sequence=expected_sequence,
				doctype=None,
				name=None,
				reason="malformed_record",
				expected_digest=None,
				actual_digest=None,
			)
		doctype = _optional_text(candidate_event, "doctype")
		record_name = _optional_text(candidate_event, "name")
		creation = _optional_text(candidate_event, "creation")
		if not doctype or not record_name or not creation:
			return None, _break_report(
				checked=record_index,
				head_digest=head_digest,
				index=record_index,
				sequence=expected_sequence,
				doctype=doctype,
				name=record_name,
				reason="malformed_record",
				expected_digest=None,
				actual_digest=_optional_text(candidate_event, "digest"),
			)

		observed_sequence = candidate_event.get("sequence")
		if isinstance(observed_sequence, bool) or observed_sequence != expected_sequence:
			return None, _break_report(
				checked=record_index,
				head_digest=head_digest,
				index=record_index,
				sequence=expected_sequence,
				doctype=doctype,
				name=record_name,
				reason="sequence_mismatch",
				expected_digest=None,
				actual_digest=_optional_text(candidate_event, "digest"),
			)

		observed_previous = candidate_event.get("previous_digest")
		if not isinstance(observed_previous, str) or observed_previous != expected_previous:
			return None, _break_report(
				checked=record_index,
				head_digest=head_digest,
				index=record_index,
				sequence=expected_sequence,
				doctype=doctype,
				name=record_name,
				reason="previous_digest_mismatch",
				expected_digest=expected_previous,
				actual_digest=observed_previous if isinstance(observed_previous, str) else None,
			)

		observed_digest = candidate_event.get("digest")
		recomputed_digest = compute_event_digest(candidate_event)
		if (
			not isinstance(observed_digest, str)
			or not DIGEST_PATTERN.fullmatch(observed_digest)
			or observed_digest != recomputed_digest
		):
			return None, _break_report(
				checked=record_index,
				head_digest=head_digest,
				index=record_index,
				sequence=expected_sequence,
				doctype=doctype,
				name=record_name,
				reason="digest_mismatch",
				expected_digest=recomputed_digest,
				actual_digest=observed_digest if isinstance(observed_digest, str) else None,
			)
		return recomputed_digest, None

	def _verify_supplied_events(self, events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
		stored_lines = self._cursor_store.read_chain_lines() if self._cursor_store is not None else []
		expected_previous = GENESIS_DIGEST
		for record_index, candidate_event in enumerate(events):
			expected_sequence = record_index + 1
			verified_digest, failure = self._verify_event_link(
				candidate_event,
				record_index=record_index,
				expected_sequence=expected_sequence,
				expected_previous=expected_previous,
				head_digest=expected_previous,
			)
			if failure is not None:
				return failure
			if record_index < len(stored_lines) and stored_lines[record_index].event is not None:
				recorded_digest = _optional_text(stored_lines[record_index].event, "digest")
				if recorded_digest is not None and recorded_digest != verified_digest:
					return _break_report(
						checked=record_index,
						head_digest=expected_previous,
						index=record_index,
						sequence=expected_sequence,
						doctype=_optional_text(candidate_event, "doctype"),
						name=_optional_text(candidate_event, "name"),
						reason="record_modified",
						expected_digest=recorded_digest,
						actual_digest=verified_digest,
					)
			expected_previous = str(verified_digest)
		return {
			"valid": True,
			"checked": len(events),
			"head_digest": expected_previous,
			"broken_at": None,
		}

	def _verify_site_chain(self) -> dict[str, Any]:
		if self._cursor_store is None or self._record_source is None:
			return {"valid": True, "checked": 0, "head_digest": GENESIS_DIGEST, "broken_at": None}

		stored_lines = self._cursor_store.read_chain_lines()
		checkpoint = self._cursor_store.read_checkpoint()
		live_records = self._record_source.read_records(len(stored_lines))

		expected_previous = GENESIS_DIGEST
		for record_index, stored_line in enumerate(stored_lines):
			expected_sequence = record_index + 1
			exported_event = stored_line.event
			verified_digest, failure = self._verify_event_link(
				exported_event,
				record_index=record_index,
				expected_sequence=expected_sequence,
				expected_previous=expected_previous,
				head_digest=expected_previous,
			)
			if failure is not None or exported_event is None:
				return failure if failure is not None else _break_report(
					checked=record_index,
					head_digest=expected_previous,
					index=record_index,
					sequence=expected_sequence,
					doctype=None,
					name=None,
					reason="malformed_record",
					expected_digest=None,
					actual_digest=None,
				)

			if record_index >= len(live_records):
				return _break_report(
					checked=record_index,
					head_digest=expected_previous,
					index=record_index,
					sequence=expected_sequence,
					doctype=_optional_text(exported_event, "doctype"),
					name=_optional_text(exported_event, "name"),
					reason="record_missing",
					expected_digest=verified_digest,
					actual_digest=None,
				)

			live_record = live_records[record_index]
			live_event = {
				**live_record,
				"sequence": expected_sequence,
				"previous_digest": expected_previous,
			}
			live_digest = compute_event_digest(live_event)
			if (
				live_record["doctype"],
				live_record["name"],
				live_record["creation"],
			) != (
				exported_event["doctype"],
				exported_event["name"],
				exported_event["creation"],
			):
				return _break_report(
					checked=record_index,
					head_digest=expected_previous,
					index=record_index,
					sequence=expected_sequence,
					doctype=_optional_text(exported_event, "doctype"),
					name=_optional_text(exported_event, "name"),
					reason="chain_order_mismatch",
					expected_digest=verified_digest,
					actual_digest=live_digest,
				)
			if live_digest != verified_digest:
				return _break_report(
					checked=record_index,
					head_digest=expected_previous,
					index=record_index,
					sequence=expected_sequence,
					doctype=_optional_text(exported_event, "doctype"),
					name=_optional_text(exported_event, "name"),
					reason="record_modified",
					expected_digest=verified_digest,
					actual_digest=live_digest,
				)
			expected_previous = str(verified_digest)

		if checkpoint is not None and checkpoint.sequence > len(stored_lines):
			return _break_report(
				checked=len(stored_lines),
				head_digest=expected_previous,
				index=len(stored_lines),
				sequence=len(stored_lines) + 1,
				doctype=checkpoint.doctype,
				name=checkpoint.name,
				reason="chain_truncated",
				expected_digest=checkpoint.digest,
				actual_digest=expected_previous,
			)

		return {
			"valid": True,
			"checked": len(stored_lines),
			"head_digest": expected_previous,
			"broken_at": None,
		}


class AuditDelivery:
	"""Manual, resumable exporter and hash-chain verifier across all site audit history types."""

	def __init__(
		self,
		site: Any,
		transport: Any = None,
		*,
		record_source: AuditRecordSource | None = None,
		cursor_store: AuditCursorStore | None = None,
		audit_history: AuditHistory | None = None,
	) -> None:
		self.site = site
		self.transport = transport
		self.record_source = (
			AuditRecordSource(site, audit_history=audit_history)
			if record_source is None
			else record_source
		)
		self.cursor_store = AuditCursorStore.for_site(site) if cursor_store is None else cursor_store
		self.cursor = self.cursor_store.cursor_path

	def deliver(self) -> dict[str, Any]:
		self.record_source.require_read_permissions()
		receiver_url = self.site.conf.get("audit_delivery_url")
		if not receiver_url or self.transport is None:
			return {"delivered": 0, "failed": True}

		checkpoint = self.cursor_store.read_checkpoint()
		next_sequence = 1 if checkpoint is None else checkpoint.sequence + 1
		previous_digest = GENESIS_DIGEST if checkpoint is None else checkpoint.digest

		delivered = 0
		for pending_record in self.record_source.pending_batch(checkpoint, limit=BATCH_SIZE):
			exported_event: dict[str, Any] = {
				**pending_record,
				"sequence": next_sequence,
				"previous_digest": previous_digest,
			}
			exported_event["digest"] = compute_event_digest(exported_event)
			try:
				response = self.transport.request(
					"POST", receiver_url, json=exported_event, timeout=5, max_bytes=65536
				)
			except self.transport.FetchError:
				return {"delivered": delivered, "failed": True}
			if not 200 <= response.status_code < 300:
				return {"delivered": delivered, "failed": True}

			self.cursor_store.record_delivered(exported_event)
			previous_digest = exported_event["digest"]
			next_sequence += 1
			delivered += 1

		return {"delivered": delivered, "failed": False}

	def verify(self, events: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
		verifier = AuditChainVerifier(
			record_source=self.record_source,
			cursor_store=self.cursor_store,
		)
		return verifier.verify(events)
