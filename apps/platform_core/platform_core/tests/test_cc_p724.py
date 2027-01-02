# SPDX-License-Identifier: MIT
"""CC-P724 (Utopia HYB-RES01): time-slot reservation with ERPNext Appointment and Booking Settings."""

from __future__ import annotations

import ast
import json
import sys
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
for app_dir in (REPO / "apps" / "platform_core", REPO / "apps" / "erpnext_bridge"):
	if str(app_dir) not in sys.path:
		sys.path.insert(0, str(app_dir))

from erpnext_bridge import appointments as bridge_adapter
from erpnext_bridge import hooks as bridge_hooks

import platform_core.ai
import platform_core.model_gateway
from platform_core.sdk import slot_reservation as contract
from platform_core.sdk.slot_reservation import (
	FakeSlotReservationProvider,
	SlotBackendUnavailableError,
	SlotConflictError,
	SlotPermissionError,
	SlotRequest,
	SlotReservationService,
	current_slot_reservations,
)

SLOT_10 = datetime(2027, 3, 10, 10, 0)
SLOT_11 = datetime(2027, 3, 10, 11, 0)
SLOT_11_15 = datetime(2027, 3, 10, 11, 15)


class FakeDeniedError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class SessionProxy:
	def __init__(self, site: Res01TrialSite):
		self._site = site

	@property
	def user(self) -> str:
		return self._site.current_user()


class FakeMissingError(Exception):
	http_status_code = 404


class AppointmentRecord:
	"""Stand-in for ERPNext 16.64.1 `Appointment` Document (commit 3eb2a9435466)."""

	def __init__(self, site: Res01TrialSite, fields: dict):
		self._site, self.doctype = site, "Appointment"
		self.name = fields.get("name") or ""
		self.scheduled_time = fields["scheduled_time"]
		self.status = fields.get("status", "Open")
		self.created_through_portal = int(fields.get("created_through_portal", 0))
		self.customer_name, self.customer_email = fields["customer_name"], fields["customer_email"]
		self.customer_details = fields.get("customer_details", "")
		self.appointment_with, self.party = fields.get("appointment_with"), fields.get("party")
		self.calendar_event = fields.get("calendar_event")

	def check_permission(self, ptype: str = "read") -> None:
		if not self._site.has_permission("Appointment", ptype, doc=self):
			raise FakeDeniedError(f"No {ptype} permission on Appointment.")

	def _validate_upstream_capacity(self, exclude_name: str | None) -> None:
		# Mirror appointment.py:164-178: upstream skips conflict check when number_of_agents == 0.
		agents_count = self._site.lock_single("Appointment Booking Settings", "number_of_agents")
		if agents_count:
			duration = self._site.single_int("appointment_duration")
			booked = self._site.count_overlapping_appointments(
				self.scheduled_time, duration, exclude_appointment=exclude_name, for_update=True
			)
			if booked >= agents_count:
				raise FakeValidationError("Time slot is not available")

	def insert(self) -> AppointmentRecord:
		self.check_permission("create")
		if self.created_through_portal:
			self.status = "Unverified"
		self._validate_upstream_capacity(None)
		with self._site.storage_lock:
			self._site.sequence += 1
			self.name = f"APMT-{self.customer_name}-{self._site.sequence:04d}"
			self.calendar_event = f"EVT-{self._site.sequence:04d}"
			self._site.events[self.calendar_event] = {"status": "Open", "starts_on": self.scheduled_time}
			self._site.appointments[self.name] = self
		return self

	def save(self) -> AppointmentRecord:
		self.check_permission("write")
		if self.status == "Open":
			self._validate_upstream_capacity(self.name)
		if self.calendar_event in self._site.events:
			self._site.events[self.calendar_event]["status"] = "Closed" if self.status == "Closed" else "Open"
		return self


class Res01TrialSite:
	"""Isolated tenant site for `res01` trial testing with row-level transaction locks."""

	def __init__(
		self,
		site_name: str,
		*,
		with_erpnext: bool = True,
		erpnext_version: str = "16.64.1",
		erpnext_license: str = "GNU General Public License (v3)",
		site_environment: str = "trial",
	):
		self.site_name, self.with_erpnext = site_name, with_erpnext
		self.erpnext_version, self.erpnext_license = erpnext_version, erpnext_license
		self.conf = {"site_environment": site_environment, "allow_tests": site_environment != "production"}
		self.flags = types.SimpleNamespace(in_test=(site_environment == "trial"))
		self.ai_enabled, self.gateway_messages = True, []
		self.capacity_mutex, self.storage_lock = threading.RLock(), threading.RLock()
		self.arrival_barrier: threading.Barrier | None = None
		self.sequence, self.appointments, self.events = 0, {}, {}
		self.singles = {
			("Appointment Booking Settings", "appointment_duration"): 30,
			("Appointment Booking Settings", "number_of_agents"): 1,
			("Appointment Booking Settings", "enable_scheduling"): 1,
			("Appointment Booking Settings", "enable_appointment_portal"): 0,
		}
		self.roles_by_user = {
			f"clerk@{site_name}": {"Sales User"},
			f"peer@{site_name}": {"Sales User"},
			f"viewer@{site_name}": {"RES01 Booking Viewer"},
			"Guest": {"Guest"},
		}
		self._thread_state = threading.local()

	def current_user(self) -> str:
		return getattr(self._thread_state, "user", f"clerk@{self.site_name}")

	def current_principal(self) -> str:
		return getattr(self._thread_state, "principal", "human_session")

	def single_int(self, field: str) -> int:
		return int(self.singles.get(("Appointment Booking Settings", field), 0) or 0)

	def lock_single(self, doctype: str, field: str, *, for_update: bool = True):
		if for_update:
			self.capacity_mutex.acquire()
			self._thread_state.held_locks = getattr(self._thread_state, "held_locks", 0) + 1
		return self.singles.get((doctype, field))

	def release_locks(self) -> None:
		held = getattr(self._thread_state, "held_locks", 0)
		self._thread_state.held_locks = 0
		for _step in range(held):
			self.capacity_mutex.release()

	def has_permission(
		self, doctype: str, ptype: str = "read", doc=None, user: str | None = None, throw: bool = False
	) -> bool:
		roles = self.roles_by_user.get(user or self.current_user(), set())
		allowed = doctype in {"Appointment", "Customer", "Lead"} and bool(
			roles & {"System Manager", "Sales Manager", "Sales User"}
		)
		if not allowed and throw:
			raise FakeDeniedError(f"Denied {ptype} on {doctype}.")
		return allowed

	def count_overlapping_appointments(
		self,
		scheduled_time: datetime,
		appointment_duration: int,
		exclude_appointment: str | None = None,
		for_update: bool = False,
	) -> int:
		if for_update:
			self.lock_single("Appointment", "overlap", for_update=True)
		if self.arrival_barrier is not None:
			try:
				self.arrival_barrier.wait(timeout=0.05)
			except threading.BrokenBarrierError:
				pass
		span = timedelta(minutes=appointment_duration)
		with self.storage_lock:
			return sum(
				1
				for row in self.appointments.values()
				if row.name != exclude_appointment
				and row.status not in ("Closed", "Unverified")
				and (scheduled_time - span) < row.scheduled_time < (scheduled_time + span)
			)

	def get_doc(self, arg1, arg2=None, for_update: bool = False):
		if isinstance(arg1, dict) and arg1.get("doctype") == "Appointment":
			return AppointmentRecord(self, arg1)
		if arg1 == "Appointment":
			if for_update:
				self.lock_single("Appointment", str(arg2), for_update=True)
			with self.storage_lock:
				found = self.appointments.get(str(arg2))
			if found is not None:
				return found
		raise FakeMissingError(f"{arg1} {arg2}")

	def frappe_namespace(self):
		def get_installed_apps(_ensure_on_bench: bool = False):
			return ["frappe", "platform_core", *(("erpnext", "erpnext_bridge") if self.with_erpnext else ())]

		def get_hooks(hook_name: str, app_name: str | None = None):
			if hook_name == "app_license":
				return {
					"frappe": ["MIT"],
					"platform_core": ["MIT"],
					"erpnext_bridge": [bridge_hooks.app_license],
					"erpnext": [self.erpnext_license],
				}.get(app_name or "", [])
			if hook_name == contract.PROVIDER_HOOK and self.with_erpnext:
				return [bridge_hooks.slot_reservation_provider]
			return []

		def get_attr(dotted_path: str):
			versions = {
				"frappe.__version__": "16.68.0",
				"platform_core.__version__": "0.1.0",
				"erpnext_bridge.__version__": "0.1.0",
			}
			if dotted_path in versions:
				return versions[dotted_path]
			if dotted_path == "erpnext.__version__":
				if not self.with_erpnext:
					raise ImportError("erpnext")
				return self.erpnext_version
			if dotted_path == bridge_hooks.slot_reservation_provider:
				return lambda: bridge_adapter.ErpnextSlotReservationProvider(frappe_module=namespace)
			if dotted_path == bridge_adapter.COUNT_OVERLAPS_PATH:
				return self.count_overlapping_appointments
			raise AttributeError(dotted_path)

		db_ns = types.SimpleNamespace(
			get_single_value=lambda dt, fld, for_update=False: self.lock_single(
				dt, fld, for_update=for_update
			),
			set_single_value=lambda dt, fld, val: self.singles.__setitem__((dt, fld), val),
		)
		namespace = types.SimpleNamespace(
			__name__="frappe",
			__version__="16.68.0",
			PermissionError=FakeDeniedError,
			ValidationError=FakeValidationError,
			DoesNotExistError=FakeMissingError,
			conf=self.conf,
			flags=self.flags,
			local=types.SimpleNamespace(site=self.site_name),
			session=SessionProxy(self),
			_=lambda text, context=None: text,
			has_permission=self.has_permission,
			get_installed_apps=get_installed_apps,
			get_hooks=get_hooks,
			get_attr=get_attr,
			get_doc=self.get_doc,
			db=db_ns,
		)
		return namespace

	def invoke(self, user: str, action_fn, *, principal: str = "human_session"):
		frappe_mod = self.frappe_namespace()

		def require_human(_stage: str, *, tool: str | None = None):
			if self.current_principal() != "human_session" or self.current_user() in ("", "Guest"):
				raise FakeDeniedError(f"Human session required for {tool}.")

		def complete(_route: str, messages: list[dict], schema=None, limit: int = 256):
			self.gateway_messages.append(messages)
			if not self.ai_enabled:
				raise TimeoutError("Model gateway unavailable.")
			payload = json.loads(messages[-1]["content"])
			return {"text": json.dumps({"slot": payload["candidates"][-1], "reason": "Later open slot"})}

		access_mod = types.SimpleNamespace(require_human=require_human)
		gateway_mod = types.SimpleNamespace(complete=complete)
		patched = {
			"frappe": frappe_mod,
			"platform_core.ai.access": access_mod,
			"platform_core.model_gateway.api": gateway_mod,
		}
		with (
			patch.dict(sys.modules, patched),
			patch.object(platform_core.ai, "access", access_mod, create=True),
			patch.object(platform_core.model_gateway, "api", gateway_mod, create=True),
		):
			self._thread_state.user, self._thread_state.principal = user, principal
			try:
				return action_fn()
			finally:
				self.release_locks()

	def concurrent_book(self, users: tuple[str, ...], slot: datetime) -> list[object]:
		frappe_mod = self.frappe_namespace()
		self.arrival_barrier = threading.Barrier(len(users))

		def worker(idx_and_user: tuple[int, str]):
			idx, caller = idx_and_user
			self._thread_state.user, self._thread_state.principal = caller, "human_session"
			try:
				svc = SlotReservationService(
					bridge_adapter.ErpnextSlotReservationProvider(frappe_module=frappe_mod),
					human_guard=lambda _stage, tool=None: None,
				)
				return svc.reserve(SlotRequest(slot, f"Visitor {idx}", f"visitor{idx}@example.test"))
			except Exception as exc:
				return exc
			finally:
				self.release_locks()

		try:
			with ThreadPoolExecutor(max_workers=len(users)) as pool:
				return list(pool.map(worker, enumerate(users, start=1)))
		finally:
			self.arrival_barrier = None


class TestSlotReservationHybRes01(unittest.TestCase):
	def test_cc_p724_a_concurrent_bookings_allow_one_across_tenants_and_roles(self):
		"""Acceptance A: concurrent requests for the same slot allow one; profile, tenants and roles hold."""
		tenant_a, tenant_b = Res01TrialSite("res01-alpha.localhost"), Res01TrialSite("res01-beta.localhost")
		report = bridge_adapter.verify_res01_trial_profile(
			tenant_a.frappe_namespace(), ensure_compatible=True
		)
		self.assertEqual((report["compatible"], report["trial"]), (True, "res01"))

		for bad_site in (
			Res01TrialSite("res01-old.localhost", erpnext_version="15.9.0"),
			Res01TrialSite("res01-prop.localhost", erpnext_license="Proprietary"),
		):
			with self.assertRaises(bridge_adapter.IncompatibleAppointmentProfileError):
				bridge_adapter.verify_res01_trial_profile(bad_site.frappe_namespace(), ensure_compatible=True)

		prod_site = Res01TrialSite("res01-prod.localhost", site_environment="production")
		with self.assertRaises(bridge_adapter.ProductionTrialRefusedError):
			bridge_adapter.configure_res01_trial(
				prod_site.frappe_namespace(), capacity=1, duration_minutes=30
			)

		fake_provider = FakeSlotReservationProvider(duration_minutes=30, capacity=1)
		fake_barrier = threading.Barrier(2)

		def book_fake(idx: int):
			fake_barrier.wait(timeout=2)
			svc = SlotReservationService(fake_provider, human_guard=lambda _s, tool=None: None)
			try:
				return svc.reserve(SlotRequest(SLOT_10, f"Guest {idx}", f"g{idx}@example.test"))
			except Exception as exc:
				return exc

		with ThreadPoolExecutor(max_workers=2) as pool:
			fake_outcomes = list(pool.map(book_fake, (1, 2)))
		self.assertEqual(sum(isinstance(entry, contract.SlotReservation) for entry in fake_outcomes), 1)
		self.assertEqual(sum(isinstance(entry, SlotConflictError) for entry in fake_outcomes), 1)

		for configured_agents in (1, 0):
			site = Res01TrialSite(f"res01-mode-{configured_agents}.localhost")
			site.singles[("Appointment Booking Settings", "number_of_agents")] = configured_agents
			outcomes = site.concurrent_book((f"clerk@{site.site_name}", f"peer@{site.site_name}"), SLOT_10)
			winners = [entry for entry in outcomes if isinstance(entry, contract.SlotReservation)]
			conflicts = [entry for entry in outcomes if isinstance(entry, SlotConflictError)]
			self.assertEqual((len(winners), len(conflicts)), (1, 1), configured_agents)
			self.assertEqual(conflicts[0].reason, "slot_unavailable")

		booked_a = tenant_a.invoke(
			"clerk@res01-alpha.localhost",
			lambda: current_slot_reservations().reserve(SlotRequest(SLOT_10, "Alpha", "alpha@example.test")),
		)
		booked_b = tenant_b.invoke(
			"clerk@res01-beta.localhost",
			lambda: current_slot_reservations().reserve(SlotRequest(SLOT_10, "Beta", "beta@example.test")),
		)
		self.assertEqual((booked_a.status, booked_b.status), ("Open", "Open"))

		for denied_caller in ("viewer@res01-alpha.localhost", "Guest"):
			with self.assertRaises(SlotPermissionError):
				tenant_a.invoke(
					denied_caller,
					lambda: current_slot_reservations().reserve(SlotRequest(SLOT_11, "No", "n@example.test")),
				)

	def test_cc_p724_b_capacity_limit_cancelled_slot_reuse_and_no_mandatory_crm_ui(self):
		"""Acceptance B: capacity is never exceeded, cancelled slots are reusable, and CRM UI stays closed."""
		site = Res01TrialSite("res01-cap.localhost")
		bridge_adapter.configure_res01_trial(
			site.frappe_namespace(),
			capacity=2,
			duration_minutes=30,
			agents=("clerk@res01-cap.localhost", "peer@res01-cap.localhost"),
		)
		caller = "clerk@res01-cap.localhost"
		policy = site.invoke(caller, lambda: current_slot_reservations().policy())
		self.assertEqual((policy.capacity, policy.duration_minutes, policy.crm_ui_required), (2, 30, False))
		self.assertEqual(site.single_int("enable_appointment_portal"), 0)
		self.assertNotIn("crm", site.frappe_namespace().get_installed_apps())

		first = site.invoke(
			caller,
			lambda: current_slot_reservations().reserve(
				SlotRequest(SLOT_11, "One", "one@example.test", party_type="Customer", party="CUST-1")
			),
		)
		second = site.invoke(
			caller,
			lambda: current_slot_reservations().reserve(SlotRequest(SLOT_11, "Two", "two@example.test")),
		)
		self.assertNotEqual(first.reservation_id, second.reservation_id)

		for blocked_slot in (SLOT_11, SLOT_11_15):
			with self.assertRaises(SlotConflictError):
				site.invoke(
					caller,
					lambda target=blocked_slot: current_slot_reservations().reserve(
						SlotRequest(target, "Overflow", "overflow@example.test")
					),
				)

		cancelled = site.invoke(caller, lambda: current_slot_reservations().cancel(first.reservation_id))
		self.assertEqual(cancelled.status, "Closed")
		self.assertEqual(
			site.events[site.appointments[first.reservation_id].calendar_event]["status"], "Closed"
		)

		reused = site.invoke(
			caller,
			lambda: current_slot_reservations().reserve(SlotRequest(SLOT_11, "Three", "t@example.test")),
		)
		self.assertEqual(reused.status, "Open")
		with self.assertRaises(SlotConflictError):
			site.invoke(
				caller,
				lambda: current_slot_reservations().reserve(SlotRequest(SLOT_11, "Four", "f@example.test")),
			)

		plain_site = Res01TrialSite("res01-plain.localhost", with_erpnext=False)
		with self.assertRaises(SlotBackendUnavailableError) as unavailable:
			plain_site.invoke(
				"clerk@res01-plain.localhost",
				lambda: current_slot_reservations().reserve(SlotRequest(SLOT_10, "Plain", "p@example.test")),
			)
		self.assertEqual(unavailable.exception.http_status_code, 503)

		tree = ast.parse(Path(contract.__file__).read_text(encoding="utf-8"))
		imported = {
			alias.name.split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.Import)
			for alias in node.names
		} | {
			(node.module or "").split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.ImportFrom) and node.module
		}
		self.assertFalse(imported & {"erpnext", "erpnext_bridge"})

	def test_cc_p724_ai_contract_masks_privacy_needs_human_and_isolates_model_outage(self):
		"""AI contract: masks personal text, writes nothing, requires human for writes, isolates outage."""
		site = Res01TrialSite("res01-ai.localhost")
		caller = "clerk@res01-ai.localhost"
		candidates = ["2027-03-10T10:00:00", "2027-03-10T10:30:00"]

		suggestion = site.invoke(
			caller,
			lambda: current_slot_reservations().suggest_slot(
				"slot_assistant",
				candidates,
				preference_note="Prefer morning for pat@example.test phone +90 555 000 0000",
			),
		)
		self.assertEqual((suggestion["slot"], suggestion["needs_human_approval"]), (candidates[1], True))
		self.assertEqual(site.appointments, {})
		sent_prompt = json.dumps(site.gateway_messages[-1])
		self.assertNotIn("pat@example.test", sent_prompt)
		self.assertNotIn("555 000 0000", sent_prompt)

		with self.assertRaises(SlotPermissionError):
			site.invoke(
				caller,
				lambda: current_slot_reservations().reserve(SlotRequest(SLOT_10, "Agent", "a@example.test")),
				principal="agent_token",
			)
		self.assertEqual(site.appointments, {})

		site.ai_enabled = False
		with self.assertRaises(TimeoutError):
			site.invoke(
				caller, lambda: current_slot_reservations().suggest_slot("slot_assistant", candidates)
			)

		booked = site.invoke(
			caller,
			lambda: current_slot_reservations().reserve(SlotRequest(SLOT_10, "Human", "h@example.test")),
		)
		self.assertEqual(booked.status, "Open")
		closed = site.invoke(caller, lambda: current_slot_reservations().cancel(booked.reservation_id))
		self.assertEqual(closed.status, "Closed")


if __name__ == "__main__":
	unittest.main()
