# SPDX-License-Identifier: MIT
"""Open time-slot reservation contract, fake port provider and AI suggestion contract (CC-P724)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from platform_core.privacy.masking import mask_text

PROVIDER_HOOK = "slot_reservation_provider"
ALLOWED_PARTY_TYPES = frozenset({"Customer", "Lead"})
SLOT_SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["slot", "reason"],
	"properties": {
		"slot": {"type": "string", "maxLength": 40},
		"reason": {"type": "string", "maxLength": 300},
	},
}


class SlotReservationError(Exception):
	"""Base contract error with stable machine reason and HTTP status."""

	http_status_code = 417
	reason = "invalid_request"


class SlotConflictError(SlotReservationError):
	http_status_code = 409
	reason = "slot_unavailable"


class SlotPermissionError(SlotReservationError):
	http_status_code = 403
	reason = "permission_denied"


class SlotNotFoundError(SlotReservationError):
	http_status_code = 404
	reason = "reservation_not_found"


class SlotBackendUnavailableError(SlotReservationError):
	http_status_code = 503
	reason = "backend_not_installed"


@dataclass(frozen=True, slots=True)
class BookingPolicy:
	duration_minutes: int
	capacity: int
	crm_ui_required: bool = False


@dataclass(frozen=True, slots=True)
class SlotRequest:
	scheduled_time: datetime
	customer_name: str
	customer_email: str
	party_type: str | None = None
	party: str | None = None
	notes: str = ""


@dataclass(frozen=True, slots=True)
class SlotReservation:
	reservation_id: str
	scheduled_time: datetime
	duration_minutes: int
	status: str


class SlotReservationProvider(Protocol):
	def policy(self) -> BookingPolicy: ...
	def reserve(self, request: SlotRequest) -> SlotReservation: ...
	def cancel(self, reservation_id: str) -> SlotReservation: ...


class FakeSlotReservationProvider:
	"""Thread-safe in-memory provider for testing the domain port without Frappe or ERPNext."""

	def __init__(
		self, *, duration_minutes: int = 30, capacity: int = 1, permitted: Callable[[], bool] | None = None
	) -> None:
		if duration_minutes < 1 or capacity < 1:
			raise ValueError("duration_minutes and capacity must be positive integers.")
		self._duration, self._capacity, self._permitted = duration_minutes, capacity, permitted
		self._lock, self._sequence = threading.Lock(), 0
		self._rows: dict[str, SlotReservation] = {}

	def _check_access(self) -> None:
		if self._permitted is not None and not self._permitted():
			raise SlotPermissionError("You do not have permission to manage slot reservations.")

	def policy(self) -> BookingPolicy:
		self._check_access()
		return BookingPolicy(duration_minutes=self._duration, capacity=self._capacity, crm_ui_required=False)

	def reserve(self, request: SlotRequest) -> SlotReservation:
		self._check_access()
		span = timedelta(minutes=self._duration)
		lower, upper = request.scheduled_time - span, request.scheduled_time + span
		with self._lock:
			overlapping = sum(
				1
				for row in self._rows.values()
				if row.status == "Open" and lower < row.scheduled_time < upper
			)
			if overlapping >= self._capacity:
				raise SlotConflictError("Time slot is not available.")
			self._sequence += 1
			reservation_id = f"FAKE-SLOT-{self._sequence:04d}"
			booked = SlotReservation(reservation_id, request.scheduled_time, self._duration, "Open")
			self._rows[reservation_id] = booked
			return booked

	def cancel(self, reservation_id: str) -> SlotReservation:
		self._check_access()
		with self._lock:
			existing = self._rows.get(reservation_id)
			if existing is None:
				raise SlotNotFoundError(f"Reservation {reservation_id} was not found.")
			closed = SlotReservation(
				existing.reservation_id, existing.scheduled_time, existing.duration_minutes, "Closed"
			)
			self._rows[reservation_id] = closed
			return closed


class SlotReservationService:
	"""Application service binding the reservation port, human-write guard and AI slot advisor."""

	def __init__(
		self, provider: SlotReservationProvider | None, *, human_guard: Callable[..., None] | None = None
	) -> None:
		self._provider = provider
		self._human_guard = human_guard

	def _require_provider(self) -> SlotReservationProvider:
		if self._provider is None:
			raise SlotBackendUnavailableError("No appointment reservation backend is installed on this site.")
		return self._provider

	def _require_human(self, tool_name: str) -> None:
		guard = self._human_guard
		if guard is None:
			from platform_core.ai import access

			guard = access.require_human
		try:
			guard("call", tool=tool_name)
		except Exception as denied:
			raise SlotPermissionError("This action needs a signed-in human session.") from denied

	def policy(self) -> BookingPolicy:
		return self._require_provider().policy()

	def reserve(self, request: SlotRequest) -> SlotReservation:
		if not isinstance(request.scheduled_time, datetime):
			raise SlotReservationError("scheduled_time must be a datetime instance.")
		if not request.customer_name.strip() or "@" not in request.customer_email:
			raise SlotReservationError("customer_name and a valid customer_email are required.")
		if (request.party_type is None) != (request.party is None):
			raise SlotReservationError("party_type and party must be provided together.")
		if request.party_type is not None and request.party_type not in ALLOWED_PARTY_TYPES:
			raise SlotReservationError("party_type must be Customer or Lead.")
		self._require_human("slot_reservation.reserve")
		return self._require_provider().reserve(request)

	def cancel(self, reservation_id: str) -> SlotReservation:
		if not isinstance(reservation_id, str) or not reservation_id.strip():
			raise SlotReservationError("reservation_id must be non-empty text.")
		self._require_human("slot_reservation.cancel")
		return self._require_provider().cancel(reservation_id.strip())

	def suggest_slot(
		self, route: str, candidates: list[str], *, preference_note: str = ""
	) -> dict[str, object]:
		"""Ask the model gateway to recommend one candidate slot without sharing PII or writing."""
		if not candidates or any(not isinstance(slot, str) or not slot.strip() for slot in candidates):
			raise SlotReservationError("At least one candidate ISO slot string is required.")
		for slot in candidates:
			datetime.fromisoformat(slot)
		from platform_core.model_gateway import api

		sanitized_note = mask_text(preference_note.strip()) if preference_note.strip() else ""
		messages = [
			{"role": "system", "content": "Select one suitable ISO slot from candidates."},
			{"role": "user", "content": json.dumps({"candidates": list(candidates), "note": sanitized_note})},
		]
		reply = json.loads(api.complete(route, messages, schema=SLOT_SUGGESTION_SCHEMA, limit=256)["text"])
		chosen = reply.get("slot")
		if chosen not in candidates:
			raise SlotReservationError("Suggested slot is not among the offered candidates.")
		return {"slot": chosen, "reason": str(reply.get("reason") or ""), "needs_human_approval": True}


def resolve_slot_provider(
	paths: list[str], loader: Callable[[str], object]
) -> SlotReservationProvider | None:
	unique = list(dict.fromkeys(path for path in paths if isinstance(path, str) and path))
	if len(unique) > 1:
		raise SlotBackendUnavailableError(
			"More than one slot reservation provider is installed on this site."
		)
	return loader(unique[0])() if unique else None


def current_slot_reservations() -> SlotReservationService:
	"""Return the slot reservation service for the active Frappe site."""
	import frappe

	provider = resolve_slot_provider(frappe.get_hooks(PROVIDER_HOOK) or [], frappe.get_attr)
	return SlotReservationService(provider)
