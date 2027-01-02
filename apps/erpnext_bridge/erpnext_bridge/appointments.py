# SPDX-License-Identifier: MIT
"""ERPNext Appointment adapter and isolated `res01` trial profile (CC-P724, Utopia HYB-RES01).

Uses ERPNext 16 `Appointment` and `Appointment Booking Settings` (commit 3eb2a9435466, v16.64.1)
without modifying upstream code, touching SQL tables directly or requiring ERPNext CRM UI / portal.
Closes the proven gap at `erpnext/crm/doctype/appointment/appointment.py:166-168` where
`number_of_agents == 0` returns early from `validate_available_time_slot` without locking or
checking overlapping appointments.
"""

from __future__ import annotations

import operator
import re
from datetime import datetime

from platform_core.sdk import SDK_VERSION
from platform_core.sdk.capabilities import parse_range
from platform_core.sdk.slot_reservation import (
	BookingPolicy,
	SlotBackendUnavailableError,
	SlotConflictError,
	SlotNotFoundError,
	SlotPermissionError,
	SlotRequest,
	SlotReservation,
	SlotReservationError,
)

TRIAL_ID = "res01"
APPOINTMENT_DOCTYPE = "Appointment"
BOOKING_SETTINGS_DOCTYPE = "Appointment Booking Settings"
COUNT_OVERLAPS_PATH = "erpnext.crm.doctype.appointment.appointment.count_overlapping_appointments"
FRAPPE_RANGE = ">=16.0.0,<17.0.0"
ERPNEXT_RANGE = ">=16.0.0,<17.0.0"
SDK_RANGE = ">=1.0.0,<2.0.0"
MIT_LICENSES = frozenset({"mit"})
ERPNEXT_LICENSES = frozenset(
	{"gpl-3.0", "gpl-3.0-only", "gpl-3.0-or-later", "gnu general public license (v3)"}
)
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_OPERATORS = {
	">=": operator.ge,
	"<=": operator.le,
	"==": operator.eq,
	"!=": operator.ne,
	">": operator.gt,
	"<": operator.lt,
}


class IncompatibleAppointmentProfileError(ValueError):
	"""Installed app version, SDK range or licence violates the res01 compatibility rules."""


class ProductionTrialRefusedError(RuntimeError):
	"""The res01 trial configuration cannot run on a production site."""


def _runtime(explicit=None):
	if explicit is not None:
		return explicit
	import frappe

	return frappe


def _version_in_range(version: object, supported_range: str) -> bool:
	matched = _RELEASE.fullmatch(version.strip()) if isinstance(version, str) else None
	if not matched:
		return False
	parsed = tuple(int(part) for part in matched.groups())
	return all(_OPERATORS[sign](parsed, bound) for sign, bound in parse_range(supported_range))


def _app_version(runtime, app_name: str) -> str | None:
	try:
		found = runtime.get_attr(f"{app_name}.__version__")
	except Exception:
		return None
	return found if isinstance(found, str) else None


def _app_license(runtime, app_name: str) -> str | None:
	declared = runtime.get_hooks("app_license", app_name=app_name) or []
	latest = declared[-1] if isinstance(declared, list) and declared else declared
	return latest.strip() if isinstance(latest, str) and latest.strip() else None


def verify_res01_trial_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict[str, object]:
	"""Verify installed Frappe, ERPNext and SDK versions, ranges and open-source licences."""
	runtime = _runtime(frappe_module)
	frappe_ver = _app_version(runtime, "frappe") or getattr(runtime, "__version__", None)
	erpnext_ver = _app_version(runtime, "erpnext")
	mit_ok = all(
		isinstance(lic := _app_license(runtime, app), str) and lic.lower() in MIT_LICENSES
		for app in ("frappe", "platform_core", "erpnext_bridge")
	)
	erpnext_lic = _app_license(runtime, "erpnext")
	erpnext_lic_ok = isinstance(erpnext_lic, str) and erpnext_lic.lower() in ERPNEXT_LICENSES
	compatible = (
		_version_in_range(frappe_ver, FRAPPE_RANGE)
		and _version_in_range(erpnext_ver, ERPNEXT_RANGE)
		and _version_in_range(SDK_VERSION, SDK_RANGE)
		and mit_ok
		and erpnext_lic_ok
	)
	report: dict[str, object] = {
		"trial": TRIAL_ID,
		"frappe_version": frappe_ver,
		"erpnext_version": erpnext_ver,
		"sdk_version": SDK_VERSION,
		"erpnext_license": erpnext_lic,
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleAppointmentProfileError(
			f"res01 needs Frappe {FRAPPE_RANGE} (MIT), ERPNext {ERPNEXT_RANGE} (GPL-3.0), SDK {SDK_RANGE}."
		)
	return report


def configure_res01_trial(
	frappe_module=None, *, capacity: int = 1, duration_minutes: int = 30, agents: tuple[str, ...] = ()
) -> dict[str, object]:
	"""Configure isolated res01 booking settings on a test/trial site without opening CRM portal."""
	runtime = _runtime(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	in_test = bool(getattr(getattr(runtime, "flags", None), "in_test", False)) or bool(
		conf.get("allow_tests")
	)
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError("res01 trial settings cannot be applied on a production site.")
	if capacity < 1 or duration_minutes < 1:
		raise ValueError("capacity and duration_minutes must be positive integers.")
	profile = verify_res01_trial_profile(runtime, ensure_compatible=True)
	effective_agents = len(agents) if agents else capacity
	runtime.db.set_single_value(BOOKING_SETTINGS_DOCTYPE, "appointment_duration", duration_minutes)
	runtime.db.set_single_value(BOOKING_SETTINGS_DOCTYPE, "number_of_agents", effective_agents)
	runtime.db.set_single_value(BOOKING_SETTINGS_DOCTYPE, "enable_appointment_portal", 0)
	return {
		**profile,
		"capacity": effective_agents,
		"duration_minutes": duration_minutes,
		"portal_enabled": False,
	}


def _error_classes(runtime, *names: str) -> tuple[type[BaseException], ...]:
	return tuple(
		cls
		for name in names
		if isinstance((cls := getattr(runtime, name, None)), type) and issubclass(cls, BaseException)
	)


class ErpnextSlotReservationProvider:
	"""ERPNext adapter implementing `SlotReservationProvider` without leaking `Document`."""

	def __init__(self, frappe_module=None) -> None:
		self._frappe = _runtime(frappe_module)

	def _require_ready(self, permission_kind: str) -> None:
		installed = set(self._frappe.get_installed_apps() or ())
		if "erpnext" not in installed:
			raise SlotBackendUnavailableError("ERPNext is not installed on this site.")
		try:
			verify_res01_trial_profile(self._frappe, ensure_compatible=True)
		except IncompatibleAppointmentProfileError as incompatible:
			raise SlotBackendUnavailableError(str(incompatible)) from incompatible
		caller = getattr(getattr(self._frappe, "session", None), "user", None)
		if not isinstance(caller, str) or not caller.strip() or caller.strip() == "Guest":
			raise SlotPermissionError("Authentication is required for slot reservations.")
		if not self._frappe.has_permission(APPOINTMENT_DOCTYPE, permission_kind):
			raise SlotPermissionError(f"Missing {permission_kind} permission on {APPOINTMENT_DOCTYPE}.")

	def policy(self) -> BookingPolicy:
		self._require_ready("read")
		settings_db = self._frappe.db
		duration = int(settings_db.get_single_value(BOOKING_SETTINGS_DOCTYPE, "appointment_duration") or 60)
		agents_count = int(settings_db.get_single_value(BOOKING_SETTINGS_DOCTYPE, "number_of_agents") or 0)
		return BookingPolicy(duration_minutes=duration, capacity=max(agents_count, 1), crm_ui_required=False)

	def reserve(self, request: SlotRequest) -> SlotReservation:
		self._require_ready("create")
		runtime = self._frappe
		if request.party_type and request.party:
			if not runtime.has_permission(request.party_type, "read", doc=request.party):
				raise SlotPermissionError(f"Missing read permission on {request.party_type}.")
		duration = int(
			runtime.db.get_single_value(BOOKING_SETTINGS_DOCTYPE, "appointment_duration", for_update=True)
			or 60
		)
		agents_count = int(
			runtime.db.get_single_value(BOOKING_SETTINGS_DOCTYPE, "number_of_agents", for_update=True) or 0
		)
		if agents_count <= 0:
			count_overlaps = runtime.get_attr(COUNT_OVERLAPS_PATH)
			if count_overlaps(request.scheduled_time, duration, for_update=True) >= 1:
				raise SlotConflictError("Time slot is not available.")
		fields: dict[str, object] = {
			"doctype": APPOINTMENT_DOCTYPE,
			"scheduled_time": request.scheduled_time,
			"status": "Open",
			"created_through_portal": 0,
			"customer_name": request.customer_name,
			"customer_email": request.customer_email,
			"customer_details": request.notes,
		}
		if request.party_type and request.party:
			fields["appointment_with"] = request.party_type
			fields["party"] = request.party
		denied = _error_classes(runtime, "PermissionError")
		invalid = _error_classes(runtime, "ValidationError")
		try:
			created = runtime.get_doc(fields).insert()
		except denied as forbidden:
			raise SlotPermissionError("Access denied while creating Appointment.") from forbidden
		except invalid as rejected:
			text = str(rejected).lower()
			if "not available" in text or "slot" in text or "holiday" in text:
				raise SlotConflictError(str(rejected)) from rejected
			raise SlotReservationError(str(rejected)) from rejected
		return SlotReservation(str(created.name), request.scheduled_time, duration, "Open")

	def cancel(self, reservation_id: str) -> SlotReservation:
		self._require_ready("write")
		runtime = self._frappe
		missing = _error_classes(runtime, "DoesNotExistError")
		denied = _error_classes(runtime, "PermissionError")
		try:
			existing = runtime.get_doc(APPOINTMENT_DOCTYPE, reservation_id, for_update=True)
			existing.check_permission("write")
			existing.status = "Closed"
			existing.save()
		except missing as not_found:
			raise SlotNotFoundError(f"Appointment {reservation_id} was not found.") from not_found
		except denied as forbidden:
			raise SlotPermissionError("Access denied while cancelling Appointment.") from forbidden
		duration = int(runtime.db.get_single_value(BOOKING_SETTINGS_DOCTYPE, "appointment_duration") or 60)
		raw_time = existing.scheduled_time
		booked_at = raw_time if isinstance(raw_time, datetime) else datetime.fromisoformat(str(raw_time))
		return SlotReservation(str(existing.name), booked_at, duration, "Closed")
