# SPDX-License-Identifier: MIT
"""CC-25: track and calculate each company's server response time separately.

Expected behaviour comes from task CC-25 and `contracts/platform_core-observability.openapi.yaml`:

- Trial clock setup: 100 milliseconds for company A, 20 milliseconds for company B.
- Company identity is bound to the server response-time measurement.
- Request durations are calculated separately per company.
- CC-25-A: delay one company's query and compare the two measurements. The first company's
  delay appears in its own measurement.
- CC-25-B: read the second company's measurements at the same time. The duration belonging
  to the first company is never added to the second company.
- Out of scope / privacy guard: measurements never contain record content.

The tests exercise the product from where Frappe calls it: the `before_request` and
`after_request` hooks registered in `hooks.py`, and the `platform_core.api.observability`
entry point `get_response_times`. When Frappe is not installed, a small thread-local
stand-in supplies only the framework interfaces used by the hooks and the API module.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import sys
import threading
import types
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
HOOKS_PATH = PACKAGE / "hooks.py"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

START_HOOK = "platform_core.observability.server_timing.start_request_timer"
FINISH_HOOK = "platform_core.observability.server_timing.add_server_timing"
READ_METHOD = "platform_core.api.observability.get_response_times"

COMPANY_A = "company-a"
COMPANY_B = "company-b"
SITE_A = "company-a.example.test"
SITE_B = "company-b.example.test"
ADMIN_A = "cc25.admin.a@company-a.example.test"
ADMIN_B = "cc25.admin.b@company-b.example.test"
MEMBER_A = "cc25.member.a@company-a.example.test"
SESSION_A = "cc25-sid-company-a"
SESSION_B = "cc25-sid-company-b"
DELAY_A_MS = 100.0
DELAY_B_MS = 20.0

SUMMARY_KEYS = {
	"company",
	"request_count",
	"last_duration_ms",
	"total_duration_ms",
	"average_duration_ms",
	"max_duration_ms",
	"p95_ms",
	"durations_ms",
}


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


class _ResponseHeaders:
	def __init__(self) -> None:
		self._entries: list[tuple[str, str]] = []

	def add(self, header_name: str, header_text: str) -> None:
		self._entries.append((header_name, header_text))

	def getlist(self, header_name: str) -> list[str]:
		lowered = header_name.lower()
		return [text for key, text in self._entries if key.lower() == lowered]


class _HttpResponse:
	def __init__(self) -> None:
		self.headers = _ResponseHeaders()


class _TrialClock:
	"""Deterministic per-thread clock so concurrent company A and B requests advance independently."""

	def __init__(self) -> None:
		self._state = threading.local()

	def reset(self, start_seconds: float = 1000.0) -> None:
		self._state.now = start_seconds

	def advance_ms(self, milliseconds: float) -> None:
		current = getattr(self._state, "now", 1000.0)
		self._state.now = current + (milliseconds / 1000.0)

	def __call__(self) -> float:
		return getattr(self._state, "now", 1000.0)


def _hook_list(hook_name: str) -> list[str]:
	tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
	for statement in tree.body:
		if isinstance(statement, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == hook_name for target in statement.targets
		):
			return ast.literal_eval(statement.value)
	raise AssertionError(f"hooks.py does not assign {hook_name}")


def _stand_in_frappe() -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda endpoint_fn: endpoint_fn

	def throw_error(message: str, exc: type[Exception] = _ValidationError) -> None:
		raise exc(message)

	local_proxy = threading.local()

	frappe_module = types.ModuleType("frappe")
	frappe_module.__path__ = []
	frappe_module.__dict__.update(
		{
			"local": local_proxy,
			"whitelist": passthrough_decorator,
			"_": lambda text: text,
			"ValidationError": _ValidationError,
			"PermissionError": _PermissionError,
			"throw": throw_error,
			"get_roles": lambda user=None: list(getattr(local_proxy, "roles", ())),
			"has_permission": lambda doctype, ptype="read", doc=None, user=None: bool(
				getattr(local_proxy, "user_read_allowed", True)
			),
		}
	)
	rate_limiter_module = types.ModuleType("frappe.rate_limiter")
	rate_limiter_module.__dict__["rate_limit"] = passthrough_decorator
	api_package = types.ModuleType("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_module,
		"frappe.rate_limiter": rate_limiter_module,
		"platform_core.api": api_package,
	}


def _load_observability_modules():
	module_names = (
		"platform_core.observability.response_time",
		"platform_core.observability.server_timing",
		"platform_core.api.observability",
	)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in module_names)
	with patch.dict(sys.modules, _stand_in_frappe()):
		for existing_name in list(sys.modules):
			if (
				existing_name.startswith("platform_core.observability")
				or existing_name == "platform_core.api.observability"
			):
				del sys.modules[existing_name]
		return tuple(importlib.import_module(name) for name in module_names)


class _MultiCompanyBench:
	"""Drives two isolated company sites through the real request hooks and API entry point."""

	def __init__(self, response_time_mod, server_timing_mod, observability_api_mod) -> None:
		self.response_time = response_time_mod
		self.server_timing = server_timing_mod
		self.observability_api = observability_api_mod
		self.clock = _TrialClock()
		self.store = response_time_mod.InMemoryResponseTimeStore()
		self.local = threading.local()
		self.roles_by_site: dict[tuple[str, str], tuple[str, ...]] = {
			(SITE_A, ADMIN_A): ("Tenant Admin",),
			(SITE_B, ADMIN_B): ("Tenant Admin",),
			(SITE_A, MEMBER_A): (),
		}
		self.allowed_user_reads: dict[tuple[str, str], bool] = {
			(SITE_A, ADMIN_A): True,
			(SITE_B, ADMIN_B): True,
			(SITE_A, MEMBER_A): True,
		}
		self.site_configs: dict[str, dict[str, str]] = {
			SITE_A: {"keycloak_organization_id": COMPANY_A},
			SITE_B: {"keycloak_organization_id": COMPANY_B},
		}

	def fake_frappe(self) -> SimpleNamespace:
		local_ref = self.local
		roles_map = self.roles_by_site
		reads_map = self.allowed_user_reads

		def throw_error(message: str, exc: type[Exception] = _ValidationError) -> None:
			raise exc(message)

		def get_roles(user: str | None = None) -> list[str]:
			active_site = getattr(local_ref, "site", "")
			session_obj = getattr(local_ref, "session", None)
			target_user = user or getattr(session_obj, "user", "")
			return list(roles_map.get((active_site, target_user), ()))

		def has_permission(
			doctype: str, ptype: str = "read", doc: str | None = None, user: str | None = None
		) -> bool:
			if doctype != "User" or ptype != "read":
				return False
			active_site = getattr(local_ref, "site", "")
			session_obj = getattr(local_ref, "session", None)
			caller = user or getattr(session_obj, "user", "")
			return bool(doc == caller and reads_map.get((active_site, caller), False))

		return SimpleNamespace(
			local=local_ref,
			cache=None,
			_=lambda text: text,
			throw=throw_error,
			get_roles=get_roles,
			has_permission=has_permission,
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
		)

	def _bind_request_context(
		self,
		*,
		site: str,
		user: str,
		session_id: str,
		path: str,
		command: str = "",
		session_site: str | None = None,
	) -> None:
		self.local.site = site
		self.local.request_site = site
		self.local.conf = dict(self.site_configs.get(site, {}))
		self.local.form_dict = {"cmd": command} if command else {}
		self.local.request = SimpleNamespace(path=path)
		bound_site = site if session_site is None else session_site
		self.local.session = SimpleNamespace(
			user=user,
			sid=session_id,
			data={"site": bound_site} if user and user != "Guest" else {},
		)
		for timer_attr in ("plt_request_started", "plt_request_company"):
			if hasattr(self.local, timer_attr):
				delattr(self.local, timer_attr)

	def execute_query_request(
		self,
		*,
		site: str,
		user: str,
		session_id: str,
		duration_ms: float,
		path: str = "/api/method/platform_core.api.collection.list_records",
		command: str = "platform_core.api.collection.list_records",
		session_site: str | None = None,
		during_query: Callable[[], None] | None = None,
	) -> tuple[_HttpResponse, dict[str, str]]:
		self.clock.reset()
		self._bind_request_context(
			site=site,
			user=user,
			session_id=session_id,
			path=path,
			command=command,
			session_site=session_site,
		)
		self.server_timing.start_request_timer(clock=self.clock)
		if during_query is not None:
			during_query()
		self.clock.advance_ms(duration_ms)
		query_payload = {
			"record_id": f"REC-{site.upper()}-0001",
			"secret_body": f"Confidential record payload of {site}",
		}
		http_response = _HttpResponse()
		self.server_timing.add_server_timing(http_response, request=self.local.request, clock=self.clock)
		return http_response, query_payload

	def read_response_times(
		self,
		*,
		target_site: str,
		user: str,
		session_id: str,
		session_site: str | None = None,
		**query_parameters,
	) -> dict[str, object]:
		self.clock.reset()
		self._bind_request_context(
			site=target_site,
			user=user,
			session_id=session_id,
			path="/api/method/platform_core.api.observability.get_response_times",
			command="platform_core.api.observability.get_response_times",
			session_site=session_site,
		)
		self.server_timing.start_request_timer(clock=self.clock)
		try:
			summary = self.observability_api.get_response_times(**query_parameters)
		finally:
			self.clock.advance_ms(2.0)
			http_response = _HttpResponse()
			self.server_timing.add_server_timing(http_response, request=self.local.request, clock=self.clock)
		return summary


class TestCC25CompanyResponseTimeTracking(unittest.TestCase):
	def setUp(self) -> None:
		self.response_time, self.server_timing, self.observability_api = _load_observability_modules()
		self.bench = _MultiCompanyBench(self.response_time, self.server_timing, self.observability_api)
		fake = self.bench.fake_frappe()
		self.tracker = self.response_time.ResponseTimeTracker(
			runtime=self.response_time.FrappeObservabilityRuntime(),
			store=self.bench.store,
			clock=self.bench.clock,
		)
		for target_module in (self.response_time, self.observability_api):
			module_patch = patch.object(target_module, "frappe", fake)
			module_patch.start()
			self.addCleanup(module_patch.stop)
		tracker_patch = patch.object(self.response_time, "default_tracker", return_value=self.tracker)
		tracker_patch.start()
		self.addCleanup(tracker_patch.stop)

	def test_hooks_and_website_allowlist_wire_the_product_entry_points(self) -> None:
		self.assertIn(START_HOOK, _hook_list("before_request"))
		self.assertIn(FINISH_HOOK, _hook_list("after_request"))
		self.assertIn(READ_METHOD, _hook_list("website_user_allowed_methods"))

	def test_cc_25_a_delayed_company_query_appears_in_own_measurement(self) -> None:
		"""CC-25-A: delay company A's query (100 ms) vs company B (20 ms) and compare both."""
		response_a, record_a = self.bench.execute_query_request(
			site=SITE_A,
			user=ADMIN_A,
			session_id=SESSION_A,
			duration_ms=DELAY_A_MS,
		)
		response_b, record_b = self.bench.execute_query_request(
			site=SITE_B,
			user=ADMIN_B,
			session_id=SESSION_B,
			duration_ms=DELAY_B_MS,
		)

		self.assertEqual(response_a.headers.getlist("Server-Timing"), ["app;dur=100.0"])
		self.assertEqual(response_b.headers.getlist("Server-Timing"), ["app;dur=20.0"])

		measurement_a = self.bench.read_response_times(target_site=SITE_A, user=ADMIN_A, session_id=SESSION_A)
		measurement_b = self.bench.read_response_times(target_site=SITE_B, user=ADMIN_B, session_id=SESSION_B)

		self.assertEqual(set(measurement_a), SUMMARY_KEYS)
		self.assertEqual(measurement_a["company"], COMPANY_A)
		self.assertEqual(measurement_a["request_count"], 1)
		self.assertEqual(measurement_a["last_duration_ms"], 100.0)
		self.assertEqual(measurement_a["total_duration_ms"], 100.0)
		self.assertEqual(measurement_a["average_duration_ms"], 100.0)
		self.assertEqual(measurement_a["max_duration_ms"], 100.0)
		self.assertEqual(measurement_a["p95_ms"], 100.0)
		self.assertEqual(measurement_a["durations_ms"], [100.0])

		self.assertGreater(measurement_a["last_duration_ms"], measurement_b["last_duration_ms"])
		self.assertEqual(measurement_a["last_duration_ms"] - measurement_b["last_duration_ms"], 80.0)

		serialized_a = json.dumps(measurement_a, sort_keys=True)
		serialized_b = json.dumps(measurement_b, sort_keys=True)
		for confidential_piece in (
			record_a["record_id"],
			record_a["secret_body"],
			record_b["record_id"],
			record_b["secret_body"],
			ADMIN_A,
			ADMIN_B,
		):
			self.assertNotIn(confidential_piece, serialized_a)
			self.assertNotIn(confidential_piece, serialized_b)

	def test_cc_25_a_company_delay_is_visible_against_its_own_earlier_measurement(self) -> None:
		"""CC-25-A: comparing company A before and after a 100 ms query delay shows the delay on A."""
		self.bench.execute_query_request(
			site=SITE_A,
			user=ADMIN_A,
			session_id=SESSION_A,
			duration_ms=20.0,
		)
		before_delay = self.bench.read_response_times(target_site=SITE_A, user=ADMIN_A, session_id=SESSION_A)

		self.bench.execute_query_request(
			site=SITE_A,
			user=ADMIN_A,
			session_id=SESSION_A,
			duration_ms=DELAY_A_MS,
		)
		after_delay = self.bench.read_response_times(target_site=SITE_A, user=ADMIN_A, session_id=SESSION_A)

		self.assertEqual(before_delay["last_duration_ms"], 20.0)
		self.assertEqual(after_delay["company"], COMPANY_A)
		self.assertEqual(after_delay["request_count"], 2)
		self.assertEqual(after_delay["last_duration_ms"], 100.0)
		self.assertEqual(after_delay["max_duration_ms"], 100.0)
		self.assertEqual(after_delay["total_duration_ms"], 120.0)
		self.assertEqual(after_delay["average_duration_ms"], 60.0)
		self.assertEqual(after_delay["p95_ms"], 100.0)
		self.assertEqual(after_delay["durations_ms"], [20.0, 100.0])

	def test_cc_25_b_concurrent_company_b_read_never_includes_company_a_duration(self) -> None:
		"""CC-25-B: read company B's measurements concurrently; company A's 100 ms is never added to B."""
		overlap_barrier = threading.Barrier(2)

		def run_company_a() -> dict[str, object]:
			self.bench.execute_query_request(
				site=SITE_A,
				user=ADMIN_A,
				session_id=SESSION_A,
				duration_ms=DELAY_A_MS,
				during_query=lambda: overlap_barrier.wait(timeout=5),
			)
			return self.bench.read_response_times(target_site=SITE_A, user=ADMIN_A, session_id=SESSION_A)

		def run_and_read_company_b() -> tuple[dict[str, object], dict[str, object]]:
			self.bench.execute_query_request(
				site=SITE_B,
				user=ADMIN_B,
				session_id=SESSION_B,
				duration_ms=DELAY_B_MS,
				during_query=lambda: overlap_barrier.wait(timeout=5),
			)
			concurrent_read = self.bench.read_response_times(
				target_site=SITE_B, user=ADMIN_B, session_id=SESSION_B
			)
			second_read = self.bench.read_response_times(
				target_site=SITE_B, user=ADMIN_B, session_id=SESSION_B
			)
			return concurrent_read, second_read

		with ThreadPoolExecutor(max_workers=2) as executor:
			future_a = executor.submit(run_company_a)
			future_b = executor.submit(run_and_read_company_b)
			summary_a = future_a.result(timeout=5)
			concurrent_b, repeated_b = future_b.result(timeout=5)

		after_both_b = self.bench.read_response_times(target_site=SITE_B, user=ADMIN_B, session_id=SESSION_B)

		self.assertEqual(summary_a["company"], COMPANY_A)
		self.assertEqual(summary_a["durations_ms"], [100.0])
		self.assertEqual(summary_a["total_duration_ms"], 100.0)

		expected_b = {
			"company": COMPANY_B,
			"request_count": 1,
			"last_duration_ms": 20.0,
			"total_duration_ms": 20.0,
			"average_duration_ms": 20.0,
			"max_duration_ms": 20.0,
			"p95_ms": 20.0,
			"durations_ms": [20.0],
		}
		self.assertEqual(concurrent_b, expected_b)
		self.assertEqual(repeated_b, expected_b)
		self.assertEqual(after_both_b, expected_b)

	def test_authorization_checks_company_user_and_record_permissions(self) -> None:
		self.bench.execute_query_request(
			site=SITE_A,
			user=ADMIN_A,
			session_id=SESSION_A,
			duration_ms=DELAY_A_MS,
		)

		with self.assertRaises(_PermissionError):
			self.bench.read_response_times(target_site=SITE_A, user="Guest", session_id="Guest")

		with self.assertRaises(_PermissionError):
			self.bench.read_response_times(target_site=SITE_A, user=MEMBER_A, session_id="cc25-sid-member-a")

		for selector_name, foreign_selector in (
			("company", COMPANY_A),
			("organization", COMPANY_A),
			("site", SITE_A),
			("tenant", COMPANY_A),
		):
			with self.subTest(selector=selector_name), self.assertRaises(_PermissionError):
				self.bench.read_response_times(
					target_site=SITE_B,
					user=ADMIN_B,
					session_id=SESSION_B,
					**{selector_name: foreign_selector},
				)

		with self.assertRaises(_ValidationError):
			self.bench.read_response_times(
				target_site=SITE_A,
				user=ADMIN_A,
				session_id=SESSION_A,
				unexpected_filter="all",
			)

		# A session cookie bound to company A is refused on company B's site.
		with self.assertRaises(_PermissionError):
			self.bench.read_response_times(
				target_site=SITE_B,
				user=ADMIN_B,
				session_id=SESSION_A,
				session_site=SITE_A,
			)

		# Removing record-level User read permission refuses the read even for a role holder.
		self.bench.allowed_user_reads[(SITE_A, ADMIN_A)] = False
		with self.assertRaises(_PermissionError):
			self.bench.read_response_times(target_site=SITE_A, user=ADMIN_A, session_id=SESSION_A)

	def test_guest_and_sign_in_requests_add_no_company_duration(self) -> None:
		self.bench.execute_query_request(
			site=SITE_A,
			user="Guest",
			session_id="Guest",
			duration_ms=90.0,
		)
		self.bench.execute_query_request(
			site=SITE_A,
			user=ADMIN_A,
			session_id=SESSION_A,
			duration_ms=85.0,
			path="/api/method/login",
			command="login",
		)
		summary_a = self.bench.read_response_times(target_site=SITE_A, user=ADMIN_A, session_id=SESSION_A)
		self.assertEqual(summary_a["request_count"], 0)
		self.assertEqual(summary_a["total_duration_ms"], 0.0)
		self.assertIsNone(summary_a["last_duration_ms"])
		self.assertEqual(summary_a["durations_ms"], [])

	def test_constructor_injected_tracker_supports_site_fallback_and_bounded_window(self) -> None:
		self.bench.site_configs[SITE_B] = {}
		bounded_store = self.response_time.InMemoryResponseTimeStore(max_samples=3)
		injected_tracker = self.response_time.ResponseTimeTracker(
			runtime=self.response_time.FrappeObservabilityRuntime(),
			store=bounded_store,
			clock=self.bench.clock,
		)
		with patch.object(self.response_time, "default_tracker", return_value=injected_tracker):
			for sample_ms in (10.0, 20.0, 30.0, 40.0):
				self.bench.execute_query_request(
					site=SITE_B,
					user=ADMIN_B,
					session_id=SESSION_B,
					duration_ms=sample_ms,
				)
			summary_b = self.bench.read_response_times(target_site=SITE_B, user=ADMIN_B, session_id=SESSION_B)

		self.assertEqual(summary_b["company"], SITE_B)
		self.assertEqual(summary_b["request_count"], 4)
		self.assertEqual(summary_b["total_duration_ms"], 100.0)
		self.assertEqual(summary_b["average_duration_ms"], 25.0)
		self.assertEqual(summary_b["max_duration_ms"], 40.0)
		self.assertEqual(summary_b["last_duration_ms"], 40.0)
		self.assertEqual(summary_b["durations_ms"], [20.0, 30.0, 40.0])
		self.assertEqual(summary_b["p95_ms"], 40.0)

	def test_frappe_cache_store_keeps_company_buckets_apart_and_validates_inputs(self) -> None:
		class _FakeCache:
			def __init__(self) -> None:
				self.entries: dict[str, object] = {}

			def get_value(self, cache_key: str, use_local_cache: bool = False):
				return self.entries.get(cache_key)

			def set_value(self, cache_key: str, payload: object, expires_in_sec: int = 0) -> None:
				self.entries[cache_key] = payload

			def delete_value(self, cache_key: str) -> None:
				self.entries.pop(cache_key, None)

		fake_cache = _FakeCache()
		cache_store = self.response_time.FrappeResponseTimeStore(
			fallback_store=self.response_time.InMemoryResponseTimeStore(),
			max_samples=4,
		)
		cached_tracker = self.response_time.ResponseTimeTracker(
			runtime=self.response_time.FrappeObservabilityRuntime(),
			store=cache_store,
			clock=self.bench.clock,
		)
		with patch.object(self.response_time.frappe, "cache", fake_cache):
			cached_tracker.record_duration(COMPANY_A, DELAY_A_MS)
			cached_tracker.record_duration(COMPANY_B, DELAY_B_MS)
			self.assertEqual(cached_tracker.summarize_company(COMPANY_A).durations_ms, (100.0,))
			self.assertEqual(cached_tracker.summarize_company(COMPANY_B).durations_ms, (20.0,))
			cached_tracker.clear(COMPANY_A)
			self.assertEqual(cached_tracker.summarize_company(COMPANY_A).request_count, 0)
			self.assertEqual(cached_tracker.summarize_company(COMPANY_B).durations_ms, (20.0,))

		for invalid_company, invalid_duration in (
			("", 10.0),
			("   ", 10.0),
			(COMPANY_A, -1.0),
			(COMPANY_A, float("nan")),
			(COMPANY_A, True),
		):
			with (
				self.subTest(company=invalid_company, duration=invalid_duration),
				self.assertRaises(ValueError),
			):
				self.response_time.RequestMeasurement(
					company=invalid_company,
					duration_ms=invalid_duration,
				)

		with self.assertRaises(ValueError):
			self.response_time.InMemoryResponseTimeStore(max_samples=0)
		with self.assertRaises(TypeError):
			self.response_time.ResponseTimeTracker(runtime=None, store=self.bench.store)
		with self.assertRaises(TypeError):
			self.response_time.ResponseTimeTracker(
				runtime=self.response_time.FrappeObservabilityRuntime(),
				store=None,
			)


if __name__ == "__main__":
	unittest.main()
