# SPDX-License-Identifier: AGPL-3.0
"""CC-47: record the deleted record count of each completed deletion operation once per company.

A ``PTR Deletion History`` entry stores only four fields from a deletion outcome:

- ``operation_id``: the identifier of the deletion operation,
- ``team``: the company (Press ``Team``) that owns the history entry,
- ``deleted_at``: the completion timestamp of the operation,
- ``deleted_count``: the non-negative count of deleted records.

Any other field in the incoming outcome (such as record names, payloads or personal data) is
discarded before storage. Repeating the same operation number with the same company, timestamp and
count leaves the single history row unchanged. Repeating the same operation number with different
details is rejected with HTTP 422. This module never initiates a deletion.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

import frappe
import requests
from frappe import _

try:
	from werkzeug.exceptions import BadGateway, ServiceUnavailable
except ModuleNotFoundError:

	class BadGateway(Exception):
		code = 502

	class ServiceUnavailable(Exception):
		code = 503

from press_tr.press_identity.deletion import (
	DELETION_CONNECT_TIMEOUT,
	KEY_REMOVAL_TIMEOUT,
	service_token,
)

DELETION_HISTORY_DOCTYPE = "PTR Deletion History"
OPERATOR_ROLE = "System Manager"
MAX_TEXT_IDENTIFIER_LENGTH = 140
MAX_OUTCOME_RESPONSE_BYTES = 262144
HISTORY_PAGE_SIZE = 100
HISTORY_FIELDS = ("operation_id", "team", "deleted_at", "deleted_count")


def history_entry_name(team: str, operation_id: str) -> str:
	"""Deterministic primary key scoped to one company and one operation number."""
	return hashlib.sha256(f"{team}\n{operation_id}".encode("utf-8")).hexdigest()


def parse_deleted_at(raw_time: object) -> datetime:
	"""Normalize a datetime or ISO-8601 timestamp to a naive UTC datetime."""
	if isinstance(raw_time, datetime):
		parsed_time = raw_time
	elif isinstance(raw_time, str) and raw_time.strip():
		parsed_time = datetime.fromisoformat(raw_time.strip())
	else:
		raise ValueError("deleted_at must be a datetime or ISO-8601 string")
	if parsed_time.tzinfo is not None:
		parsed_time = parsed_time.astimezone(timezone.utc).replace(tzinfo=None)
	return parsed_time


def clean_identifier(raw_identifier: object, field_label: str) -> str:
	if not isinstance(raw_identifier, str):
		raise ValueError(f"{field_label} must be a string")
	trimmed = raw_identifier.strip()
	if not trimmed or len(trimmed) > MAX_TEXT_IDENTIFIER_LENGTH:
		raise ValueError(f"{field_label} must be between 1 and {MAX_TEXT_IDENTIFIER_LENGTH} characters")
	if any(ord(character) < 32 for character in trimmed):
		raise ValueError(f"{field_label} must not contain control characters")
	return trimmed


@dataclass(frozen=True)
class DeletionOutcome:
	"""Sanitized deletion outcome carrying only operation ID, company, time and count."""

	operation_id: str
	team: str
	deleted_at: datetime
	deleted_count: int

	@classmethod
	def from_event(cls, raw_event: Mapping[str, object]) -> DeletionOutcome:
		if not isinstance(raw_event, Mapping):
			raise ValueError("deletion outcome must be a mapping")
		operation_id = clean_identifier(raw_event.get("operation_id"), "operation_id")
		team = clean_identifier(raw_event.get("team"), "team")
		deleted_at = parse_deleted_at(raw_event.get("deleted_at"))
		raw_count = raw_event.get("deleted_count")
		if type(raw_count) is not int or raw_count < 0:
			raise ValueError("deleted_count must be a non-negative integer")
		return cls(
			operation_id=operation_id,
			team=team,
			deleted_at=deleted_at,
			deleted_count=raw_count,
		)

	def to_history_entry(self) -> dict[str, object]:
		return {
			"operation_id": self.operation_id,
			"team": self.team,
			"deleted_at": self.deleted_at.isoformat(),
			"deleted_count": self.deleted_count,
		}


class DeletionEventSource(Protocol):
	"""Contract for reading completed deletion outcome events of one company."""

	def fetch_outcomes(self, team: str) -> Iterable[Mapping[str, object]]:
		"""Return raw deletion outcome mappings for ``team``."""


class LocalDeletionEventSource:
	"""In-process deletion event source for local replay and deterministic event streams."""

	def __init__(self, events: Iterable[Mapping[str, object]]):
		self._events = tuple(dict(event_entry) for event_entry in events)

	def fetch_outcomes(self, team: str) -> list[dict[str, object]]:
		return [dict(event_entry) for event_entry in self._events if event_entry.get("team") == team]


class IdentitySyncDeletionEventSource:
	"""Reads completed deletion outcomes of one company from identity-sync over HTTP GET."""

	def __init__(self, frappe_module):
		self.frappe = frappe_module

	def fetch_outcomes(self, team: str) -> list[dict[str, object]]:
		service_url = getattr(self.frappe.conf, "identity_sync_url", None)
		client_credential = getattr(self.frappe.conf, "press_service_client_secret", None)
		if not service_url or not client_credential:
			raise ServiceUnavailable(
				_("Configure the account deletion service.", context="press_tr")
			)
		access_jwt = service_token(client_credential)
		try:
			response = requests.get(
				f"{service_url.rstrip('/')}/v1/deletion-outcomes",
				headers={"Authorization": f"Bearer {access_jwt}"},
				params={"team": team},
				timeout=(DELETION_CONNECT_TIMEOUT, KEY_REMOVAL_TIMEOUT),
				allow_redirects=False,
				stream=True,
			)
		except requests.RequestException:
			raise BadGateway() from None
		try:
			if response.status_code != 200:
				raise BadGateway()
			response_body = response.raw.read(MAX_OUTCOME_RESPONSE_BYTES + 1, decode_content=True)
			if len(response_body) > MAX_OUTCOME_RESPONSE_BYTES:
				raise BadGateway()
			parsed_payload = json.loads(response_body)
			if not isinstance(parsed_payload, dict):
				raise BadGateway()
			raw_outcomes = parsed_payload.get("outcomes")
			if not isinstance(raw_outcomes, list) or any(
				not isinstance(event_entry, Mapping) for event_entry in raw_outcomes
			):
				raise BadGateway()
			return [dict(event_entry) for event_entry in raw_outcomes]
		except (requests.RequestException, OSError, ValueError, AttributeError):
			raise BadGateway() from None
		finally:
			response.close()


class DeletionHistoryStore(Protocol):
	"""Persistence contract for company deletion history entries."""

	def find_locked(self, team: str, operation_id: str) -> dict[str, object] | None:
		"""Read one stored history row under a row lock."""

	def insert_once(self, outcome: DeletionOutcome) -> bool:
		"""Insert a sanitized outcome once. Return False when the operation number already exists."""

	def list_for_team(self, team: str) -> list[dict[str, object]]:
		"""List all stored history entries of ``team``."""


class FrappeDeletionHistoryStore:
	"""Reads and writes ``PTR Deletion History`` rows through Frappe with permission checks."""

	def __init__(self, frappe_module):
		self.frappe = frappe_module

	def find_locked(self, team: str, operation_id: str) -> dict[str, object] | None:
		entry_name = history_entry_name(team, operation_id)
		return self.frappe.db.get_value(
			DELETION_HISTORY_DOCTYPE,
			entry_name,
			list(HISTORY_FIELDS),
			as_dict=True,
			for_update=True,
		)

	def insert_once(self, outcome: DeletionOutcome) -> bool:
		entry_name = history_entry_name(outcome.team, outcome.operation_id)
		doc = self.frappe.get_doc(
			{
				"doctype": DELETION_HISTORY_DOCTYPE,
				"team": outcome.team,
				"operation_id": outcome.operation_id,
				"deleted_at": outcome.deleted_at,
				"deleted_count": outcome.deleted_count,
			}
		)
		try:
			doc.insert(set_name=entry_name)
		except self.frappe.DuplicateEntryError:
			return False
		return True

	def list_for_team(self, team: str) -> list[dict[str, object]]:
		collected_rows: list[dict[str, object]] = []
		cursor_name: str | None = None
		while True:
			page_filters: dict[str, object] = {"team": team}
			if cursor_name is not None:
				page_filters["name"] = [">", cursor_name]
			page_rows = self.frappe.get_list(
				DELETION_HISTORY_DOCTYPE,
				filters=page_filters,
				fields=["name", *HISTORY_FIELDS],
				order_by="name asc",
				limit_page_length=HISTORY_PAGE_SIZE,
			)
			for stored_row in page_rows:
				collected_rows.append(
					{
						"operation_id": str(stored_row["operation_id"]),
						"team": str(stored_row["team"]),
						"deleted_at": parse_deleted_at(stored_row["deleted_at"]).isoformat(),
						"deleted_count": int(stored_row["deleted_count"]),
					}
				)
			if len(page_rows) < HISTORY_PAGE_SIZE:
				break
			cursor_name = str(page_rows[-1]["name"])
		collected_rows.sort(key=lambda entry: (str(entry["deleted_at"]), str(entry["operation_id"])))
		return collected_rows


class DeletionHistoryRecorder:
	"""Records sanitized deletion counts per company without duplicating operation numbers."""

	def __init__(
		self,
		history_store: DeletionHistoryStore,
		event_source: DeletionEventSource | None = None,
	):
		self.history_store = history_store
		self.event_source = event_source

	def record_outcome(
		self,
		raw_event: Mapping[str, object],
		*,
		expected_team: str | None = None,
	) -> dict[str, object]:
		try:
			outcome = DeletionOutcome.from_event(raw_event)
		except ValueError:
			frappe.throw(
				_(
					"Send a valid deletion outcome with operation ID, company, time and count.",
					context="press_tr",
				),
				frappe.ValidationError,
			)
		if expected_team is not None and outcome.team != expected_team:
			frappe.throw(
				_("The deletion outcome does not belong to the requested company.", context="press_tr"),
				frappe.ValidationError,
			)

		created = False
		existing_row = self.history_store.find_locked(outcome.team, outcome.operation_id)
		if existing_row is None:
			created = self.history_store.insert_once(outcome)
			if not created:
				existing_row = self.history_store.find_locked(outcome.team, outcome.operation_id)
		if existing_row is not None:
			self._verify_matching_row(existing_row, outcome)

		summary = self.team_history(outcome.team)
		return {
			"team": outcome.team,
			"created": created,
			"entry": outcome.to_history_entry(),
			"total_deleted": summary["total_deleted"],
		}

	def sync_team(self, team: str) -> dict[str, object]:
		if self.event_source is None:
			frappe.throw(
				_("Configure a deletion event source before syncing company history.", context="press_tr"),
				frappe.ValidationError,
			)
		for raw_event in self.event_source.fetch_outcomes(team):
			self.record_outcome(raw_event, expected_team=team)
		return self.team_history(team)

	def team_history(self, team: str) -> dict[str, object]:
		history_entries = self.history_store.list_for_team(team)
		total_deleted = sum(int(entry["deleted_count"]) for entry in history_entries)
		return {
			"team": team,
			"total_deleted": total_deleted,
			"entries": history_entries,
		}

	def _verify_matching_row(
		self,
		existing_row: Mapping[str, object],
		outcome: DeletionOutcome,
	) -> None:
		stored_time = parse_deleted_at(existing_row.get("deleted_at"))
		stored_count = existing_row.get("deleted_count")
		stored_team = existing_row.get("team")
		if (
			stored_team != outcome.team
			or stored_time != outcome.deleted_at
			or int(stored_count) != outcome.deleted_count
		):
			conflict_error = type(
				"DeletionOperationConflictError",
				(frappe.ValidationError,),
				{"http_status_code": 422},
			)
			frappe.throw(
				_(
					"This deletion operation number is already recorded with different details.",
					context="press_tr",
				),
				conflict_error,
			)
