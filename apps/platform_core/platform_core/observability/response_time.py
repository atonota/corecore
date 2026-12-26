# SPDX-License-Identifier: MIT
"""CC-25: per-company server response-time tracking and summary calculation.

Each company runs on its own Frappe site. Every measured signed-in request binds the
server-resolved company identity (`keycloak_organization_id` when configured, otherwise the
pinned site name) to its duration in milliseconds. Measurements never store record content,
query strings, routes or personal fields.

`ResponseTimeTracker` receives its collaborators (`runtime`, `store`, `clock`) through the
constructor so each rule can be tested in isolation and driven through the real request hooks.
"""

from __future__ import annotations

import math
import re
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from math import ceil
from threading import Lock
from time import perf_counter
from typing import Protocol

import frappe

START_KEY = "plt_request_started"
COMPANY_KEY = "plt_request_company"
SITE_ORGANIZATION_KEY = "keycloak_organization_id"
SESSION_SITE_FIELD = "site"
CACHE_KEY_PREFIX = "plt_response_time:"
CACHE_LOCK_PREFIX = "plt_response_time_lock:"
STATUS_CACHE_KEY_PREFIX = "plt_response_status:"
SERVER_ERROR_STATUS = 500
DEFAULT_MAX_SAMPLES = 200
CACHE_TTL_SECONDS = 86_400

ALLOWED_READER_ROLES = frozenset({"System Manager", "Tenant Admin"})
FOREIGN_SELECTOR_FIELDS = frozenset({"company", "organization", "site", "tenant"})

SIGN_IN_PATH = re.compile(
	r"/api/(?:v[12]/)?method/(?:login|platform_core\.api\.auth\.keycloak_callback|sign_in\.complete)/?"
)
SIGN_IN_COMMANDS = frozenset({"login", "platform_core.api.auth.keycloak_callback", "sign_in.complete"})
# CC-P193: the Prometheus scrape is a self-read too, so scraping never changes the measured series.
SELF_READ_PATH = re.compile(
	r"/api/(?:v[12]/)?method/platform_core\.api\.observability\.(?:get_response_times|get_metrics)/?"
)
SELF_READ_COMMANDS = frozenset(
	{"platform_core.api.observability.get_response_times", "platform_core.api.observability.get_metrics"}
)


def normalize_site_identifier(raw_site: object) -> str:
	"""Return a lowercase hostname or site identifier without port."""
	if not isinstance(raw_site, str):
		return ""
	cleaned = raw_site.strip().lower()
	if not cleaned:
		return ""
	if cleaned.startswith("["):
		closing = cleaned.find("]")
		return cleaned[: closing + 1] if closing != -1 else cleaned
	if cleaned.count(":") == 1:
		return cleaned.split(":", 1)[0].strip()
	return cleaned


def _clean_company(company: object) -> str:
	clean_company = company.strip() if isinstance(company, str) else ""
	if not clean_company:
		raise ValueError("company must be a non-empty string.")
	return clean_company


def _valid_duration_number(candidate: object) -> bool:
	return (
		isinstance(candidate, (int, float))
		and not isinstance(candidate, bool)
		and math.isfinite(candidate)
		and candidate >= 0.0
	)


def nearest_percentile(samples: tuple[float, ...] | list[float], rank: int) -> float | None:
	"""Nearest-rank percentile for `rank` in 1..100. Returns None when `samples` is empty."""
	if not samples:
		return None
	ordered = sorted(samples)
	index = max(ceil(rank / 100 * len(ordered)), 1) - 1
	return ordered[index]


@dataclass(frozen=True, slots=True)
class RequestMeasurement:
	"""One server response-time measurement bound strictly to a company identity."""

	company: str
	duration_ms: float

	def __post_init__(self) -> None:
		if not isinstance(self.company, str) or not self.company.strip():
			raise ValueError("company must be a non-empty string.")
		if not _valid_duration_number(self.duration_ms):
			raise ValueError("duration_ms must be a finite non-negative number.")
		object.__setattr__(self, "company", self.company.strip())
		object.__setattr__(self, "duration_ms", float(self.duration_ms))


@dataclass(frozen=True, slots=True)
class CompanyBucketSnapshot:
	"""Immutable snapshot of accumulated request durations for one company."""

	company: str
	request_count: int
	total_duration_ms: float
	max_duration_ms: float | None
	last_duration_ms: float | None
	durations_ms: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class CompanyResponseSummary:
	"""Calculated per-company response-time metrics without record or user content."""

	company: str
	request_count: int
	last_duration_ms: float | None
	total_duration_ms: float
	average_duration_ms: float | None
	max_duration_ms: float | None
	p95_ms: float | None
	durations_ms: tuple[float, ...]

	def as_dict(self) -> dict[str, object]:
		return {
			"company": self.company,
			"request_count": self.request_count,
			"last_duration_ms": self.last_duration_ms,
			"total_duration_ms": self.total_duration_ms,
			"average_duration_ms": self.average_duration_ms,
			"max_duration_ms": self.max_duration_ms,
			"p95_ms": self.p95_ms,
			"durations_ms": list(self.durations_ms),
		}


@dataclass(frozen=True, slots=True)
class CompanyStatusCounts:
	"""CC-P193: finished responses and 5xx responses of one company. No route, user or record."""

	company: str
	responses: int
	server_errors: int


class ResponseTimeStore(Protocol):
	"""Storage port keeping per-company response-time buckets apart."""

	def record(self, measurement: RequestMeasurement) -> None:
		"""Append one company-bound measurement."""

	def snapshot(self, company: str) -> CompanyBucketSnapshot:
		"""Read an isolated snapshot of `company`."""

	def clear(self, company: str | None = None) -> None:
		"""Reset one company's measurements or every company bucket."""

	def record_status(self, company: str, server_error: bool) -> None:
		"""CC-P193: count one finished response of `company`, and whether it was a 5xx."""

	def status_counts(self, company: str) -> CompanyStatusCounts:
		"""CC-P193: read the response counters of `company` only."""


class ObservabilityRuntime(Protocol):
	"""Runtime port reading current site, company, user and request attributes."""

	def current_company(self) -> str:
		"""Return the server-resolved company identifier of the active site, or empty string."""

	def current_user(self) -> str:
		"""Return the authenticated user name, or empty/Guest when unauthenticated."""

	def current_roles(self) -> frozenset[str]:
		"""Return the roles held by the current user on the active site."""

	def has_cross_site_session(self) -> bool:
		"""True when the open session cookie is bound to another company site."""

	def active_command_and_path(self) -> tuple[str, str]:
		"""Return `(command_name, request_path)` for the active request."""

	def remember_start(self, started_at: float, company: str) -> None:
		"""Store the request start timestamp and initial company on the request context."""

	def read_start(self) -> tuple[float | None, str]:
		"""Read `(started_at, started_company)` from the request context."""

	def deny_permission(self, message: str) -> None:
		"""Abort with a translated framework PermissionError."""

	def deny_validation(self, message: str) -> None:
		"""Abort with a translated framework ValidationError."""


class _MutableCompanyBucket:
	__slots__ = ("last_duration_ms", "max_duration_ms", "request_count", "samples", "total_duration_ms")

	def __init__(self, max_samples: int) -> None:
		self.request_count = 0
		self.total_duration_ms = 0.0
		self.max_duration_ms: float | None = None
		self.last_duration_ms: float | None = None
		self.samples: deque[float] = deque(maxlen=max_samples)


class InMemoryResponseTimeStore:
	"""Thread-safe in-memory per-company response-time store with bounded sample retention."""

	def __init__(self, max_samples: int = DEFAULT_MAX_SAMPLES) -> None:
		if not isinstance(max_samples, int) or isinstance(max_samples, bool) or max_samples < 1:
			raise ValueError("max_samples must be a positive integer.")
		self._max_samples = max_samples
		self._buckets: dict[str, _MutableCompanyBucket] = {}
		self._status: dict[str, tuple[int, int]] = {}
		self._lock = Lock()

	def record(self, measurement: RequestMeasurement) -> None:
		if not isinstance(measurement, RequestMeasurement):
			raise TypeError("measurement must be a RequestMeasurement.")
		with self._lock:
			bucket = self._buckets.get(measurement.company)
			if bucket is None:
				bucket = _MutableCompanyBucket(self._max_samples)
				self._buckets[measurement.company] = bucket
			bucket.request_count += 1
			bucket.total_duration_ms += measurement.duration_ms
			bucket.last_duration_ms = measurement.duration_ms
			if bucket.max_duration_ms is None or measurement.duration_ms > bucket.max_duration_ms:
				bucket.max_duration_ms = measurement.duration_ms
			bucket.samples.append(measurement.duration_ms)

	def snapshot(self, company: str) -> CompanyBucketSnapshot:
		clean_company = company.strip() if isinstance(company, str) else ""
		if not clean_company:
			raise ValueError("company must be a non-empty string.")
		with self._lock:
			bucket = self._buckets.get(clean_company)
			if bucket is None:
				return CompanyBucketSnapshot(
					company=clean_company,
					request_count=0,
					total_duration_ms=0.0,
					max_duration_ms=None,
					last_duration_ms=None,
					durations_ms=(),
				)
			return CompanyBucketSnapshot(
				company=clean_company,
				request_count=bucket.request_count,
				total_duration_ms=bucket.total_duration_ms,
				max_duration_ms=bucket.max_duration_ms,
				last_duration_ms=bucket.last_duration_ms,
				durations_ms=tuple(bucket.samples),
			)

	def clear(self, company: str | None = None) -> None:
		with self._lock:
			if company is None:
				self._buckets.clear()
				self._status.clear()
			elif isinstance(company, str) and company.strip():
				self._buckets.pop(company.strip(), None)
				self._status.pop(company.strip(), None)

	def record_status(self, company: str, server_error: bool) -> None:
		clean_company = _clean_company(company)
		with self._lock:
			responses, server_errors = self._status.get(clean_company, (0, 0))
			self._status[clean_company] = (responses + 1, server_errors + (1 if server_error else 0))

	def status_counts(self, company: str) -> CompanyStatusCounts:
		clean_company = _clean_company(company)
		with self._lock:
			responses, server_errors = self._status.get(clean_company, (0, 0))
		return CompanyStatusCounts(company=clean_company, responses=responses, server_errors=server_errors)


class FrappeResponseTimeStore:
	"""Stores per-company buckets in site Redis cache when available, else in fallback memory."""

	def __init__(
		self,
		fallback_store: ResponseTimeStore,
		max_samples: int = DEFAULT_MAX_SAMPLES,
	) -> None:
		if (
			fallback_store is None
			or not callable(getattr(fallback_store, "record", None))
			or not callable(getattr(fallback_store, "snapshot", None))
			or not callable(getattr(fallback_store, "clear", None))
		):
			raise TypeError("FrappeResponseTimeStore requires a ResponseTimeStore fallback_store.")
		if not isinstance(max_samples, int) or isinstance(max_samples, bool) or max_samples < 1:
			raise ValueError("max_samples must be a positive integer.")
		self._fallback_store = fallback_store
		self._max_samples = max_samples
		self._lock = Lock()

	@staticmethod
	def _cache_backend():
		cache_client = getattr(frappe, "cache", None)
		if cache_client is None:
			return None
		if callable(getattr(cache_client, "get_value", None)) and callable(
			getattr(cache_client, "set_value", None)
		):
			return cache_client
		return None

	@staticmethod
	def _cache_lock(cache_client, company: str):
		lock_builder = getattr(cache_client, "lock", None)
		if callable(lock_builder):
			return lock_builder(f"{CACHE_LOCK_PREFIX}{company}", timeout=5)
		return nullcontext()

	def record(self, measurement: RequestMeasurement) -> None:
		if not isinstance(measurement, RequestMeasurement):
			raise TypeError("measurement must be a RequestMeasurement.")
		cache_client = self._cache_backend()
		if cache_client is None:
			self._fallback_store.record(measurement)
			return
		cache_key = f"{CACHE_KEY_PREFIX}{measurement.company}"
		try:
			with self._lock, self._cache_lock(cache_client, measurement.company):
				stored = cache_client.get_value(cache_key, use_local_cache=False)
				if not isinstance(stored, dict) or stored.get("company") != measurement.company:
					stored = {
						"company": measurement.company,
						"request_count": 0,
						"total_duration_ms": 0.0,
						"max_duration_ms": None,
						"last_duration_ms": None,
						"durations_ms": [],
					}
				previous_samples = [
					float(entry)
					for entry in (stored.get("durations_ms") or [])
					if _valid_duration_number(entry)
				]
				previous_samples.append(measurement.duration_ms)
				retained_samples = previous_samples[-self._max_samples :]
				previous_max = stored.get("max_duration_ms")
				updated_max = (
					max(float(previous_max), measurement.duration_ms)
					if _valid_duration_number(previous_max)
					else measurement.duration_ms
				)
				previous_count = stored.get("request_count")
				updated_count = (
					previous_count if isinstance(previous_count, int) and previous_count >= 0 else 0
				) + 1
				previous_total = stored.get("total_duration_ms")
				updated_total = (
					float(previous_total) if _valid_duration_number(previous_total) else 0.0
				) + measurement.duration_ms
				cache_client.set_value(
					cache_key,
					{
						"company": measurement.company,
						"request_count": updated_count,
						"total_duration_ms": updated_total,
						"max_duration_ms": updated_max,
						"last_duration_ms": measurement.duration_ms,
						"durations_ms": retained_samples,
					},
					expires_in_sec=CACHE_TTL_SECONDS,
				)
		except Exception:
			self._fallback_store.record(measurement)

	def snapshot(self, company: str) -> CompanyBucketSnapshot:
		clean_company = company.strip() if isinstance(company, str) else ""
		if not clean_company:
			raise ValueError("company must be a non-empty string.")
		cache_client = self._cache_backend()
		if cache_client is None:
			return self._fallback_store.snapshot(clean_company)
		cache_key = f"{CACHE_KEY_PREFIX}{clean_company}"
		try:
			stored = cache_client.get_value(cache_key, use_local_cache=False)
		except Exception:
			return self._fallback_store.snapshot(clean_company)
		if not isinstance(stored, dict) or stored.get("company") != clean_company:
			return CompanyBucketSnapshot(
				company=clean_company,
				request_count=0,
				total_duration_ms=0.0,
				max_duration_ms=None,
				last_duration_ms=None,
				durations_ms=(),
			)
		samples = tuple(
			float(entry) for entry in (stored.get("durations_ms") or []) if _valid_duration_number(entry)
		)
		raw_count = stored.get("request_count")
		request_count = raw_count if isinstance(raw_count, int) and raw_count >= 0 else len(samples)
		raw_total = stored.get("total_duration_ms")
		total_ms = float(raw_total) if _valid_duration_number(raw_total) else sum(samples)
		raw_max = stored.get("max_duration_ms")
		max_ms = float(raw_max) if _valid_duration_number(raw_max) else (max(samples) if samples else None)
		raw_last = stored.get("last_duration_ms")
		last_ms = float(raw_last) if _valid_duration_number(raw_last) else (samples[-1] if samples else None)
		return CompanyBucketSnapshot(
			company=clean_company,
			request_count=request_count,
			total_duration_ms=total_ms,
			max_duration_ms=max_ms,
			last_duration_ms=last_ms,
			durations_ms=samples,
		)

	def clear(self, company: str | None = None) -> None:
		self._fallback_store.clear(company)
		cache_client = self._cache_backend()
		if cache_client is None or not callable(getattr(cache_client, "delete_value", None)):
			return
		try:
			if isinstance(company, str) and company.strip():
				cache_client.delete_value(f"{CACHE_KEY_PREFIX}{company.strip()}")
				cache_client.delete_value(f"{STATUS_CACHE_KEY_PREFIX}{company.strip()}")
		except Exception:
			return

	def _status_pipeline(self, company: str):
		"""Return `(pipeline, key)` for atomic Redis counters, or None without a Redis cache."""
		cache_client = self._cache_backend()
		pipeline_builder = getattr(cache_client, "pipeline", None) if cache_client is not None else None
		key_builder = getattr(cache_client, "make_key", None) if cache_client is not None else None
		if not callable(pipeline_builder) or not callable(key_builder):
			return None
		return pipeline_builder(), key_builder(f"{STATUS_CACHE_KEY_PREFIX}{company}")

	def record_status(self, company: str, server_error: bool) -> None:
		clean_company = _clean_company(company)
		try:
			target = self._status_pipeline(clean_company)
			if target is None:
				self._fallback_store.record_status(clean_company, server_error)
				return
			# Atomic HINCRBY: no lock, so one company's traffic never waits on another request.
			pipeline, status_key = target
			pipeline.hincrby(status_key, "responses", 1)
			if server_error:
				pipeline.hincrby(status_key, "server_errors", 1)
			pipeline.expire(status_key, CACHE_TTL_SECONDS)
			pipeline.execute()
		except Exception:
			self._fallback_store.record_status(clean_company, server_error)

	def status_counts(self, company: str) -> CompanyStatusCounts:
		clean_company = _clean_company(company)
		try:
			target = self._status_pipeline(clean_company)
			if target is None:
				return self._fallback_store.status_counts(clean_company)
			pipeline, status_key = target
			pipeline.hmget(status_key, ["responses", "server_errors"])
			responses, server_errors = pipeline.execute()[0]
		except Exception:
			return self._fallback_store.status_counts(clean_company)
		return CompanyStatusCounts(
			company=clean_company,
			responses=int(responses or 0),
			server_errors=int(server_errors or 0),
		)


class FrappeObservabilityRuntime:
	"""Reads company, site, user, role and request state from `frappe.local`."""

	@staticmethod
	def _active_site() -> str:
		local_state = getattr(frappe, "local", None)
		if local_state is None:
			return ""
		pinned = normalize_site_identifier(getattr(local_state, "request_site", None))
		if pinned:
			return pinned
		return normalize_site_identifier(getattr(local_state, "site", None))

	@staticmethod
	def _site_config() -> Mapping[str, object]:
		local_state = getattr(frappe, "local", None)
		local_conf = getattr(local_state, "conf", None) if local_state is not None else None
		if isinstance(local_conf, Mapping):
			return local_conf
		global_conf = getattr(frappe, "conf", None)
		if isinstance(global_conf, Mapping):
			return global_conf
		return {}

	def current_company(self) -> str:
		configured_org = self._site_config().get(SITE_ORGANIZATION_KEY)
		if isinstance(configured_org, str) and configured_org.strip():
			return configured_org.strip()
		return self._active_site()

	def current_user(self) -> str:
		local_state = getattr(frappe, "local", None)
		active_session = getattr(local_state, "session", None) if local_state is not None else None
		if active_session is None:
			active_session = getattr(frappe, "session", None)
		user_name = getattr(active_session, "user", None)
		return user_name if isinstance(user_name, str) else ""

	def current_roles(self) -> frozenset[str]:
		role_reader = getattr(frappe, "get_roles", None)
		if not callable(role_reader):
			return frozenset()
		roles = role_reader()
		return frozenset(role for role in (roles or ()) if isinstance(role, str))

	def has_cross_site_session(self) -> bool:
		active_site = self._active_site()
		if not active_site:
			return False
		local_state = getattr(frappe, "local", None)
		active_session = getattr(local_state, "session", None) if local_state is not None else None
		session_bag = getattr(active_session, "data", None) if active_session is not None else None
		if not isinstance(session_bag, Mapping):
			return False
		bound_site = normalize_site_identifier(session_bag.get(SESSION_SITE_FIELD))
		return bool(bound_site and bound_site != active_site)

	def active_command_and_path(self) -> tuple[str, str]:
		local_state = getattr(frappe, "local", None)
		form_fields = getattr(local_state, "form_dict", None) if local_state is not None else None
		command = ""
		if isinstance(form_fields, Mapping):
			raw_command = form_fields.get("cmd")
			if isinstance(raw_command, str):
				command = raw_command
		active_request = getattr(local_state, "request", None) if local_state is not None else None
		raw_path = getattr(active_request, "path", "") if active_request is not None else ""
		return command, raw_path if isinstance(raw_path, str) else ""

	def remember_start(self, started_at: float, company: str) -> None:
		setattr(frappe.local, START_KEY, started_at)
		setattr(frappe.local, COMPANY_KEY, company)

	def read_start(self) -> tuple[float | None, str]:
		started_at = getattr(frappe.local, START_KEY, None)
		started_company = getattr(frappe.local, COMPANY_KEY, "")
		valid_start = float(started_at) if _valid_duration_number(started_at) else None
		clean_company = started_company if isinstance(started_company, str) else ""
		return valid_start, clean_company

	def deny_permission(self, message: str) -> None:
		translator = getattr(frappe, "_", lambda text: text)
		error_class = getattr(frappe, "PermissionError", PermissionError)
		frappe.throw(translator(message), error_class)

	def deny_validation(self, message: str) -> None:
		translator = getattr(frappe, "_", lambda text: text)
		error_class = getattr(frappe, "ValidationError", ValueError)
		frappe.throw(translator(message), error_class)


class ResponseTimeTracker:
	"""Tracks and summarizes server response times separately per company."""

	def __init__(
		self,
		*,
		runtime: ObservabilityRuntime,
		store: ResponseTimeStore,
		clock: Callable[[], float] = perf_counter,
	) -> None:
		if (
			runtime is None
			or not callable(getattr(runtime, "current_company", None))
			or not callable(getattr(runtime, "current_user", None))
		):
			raise TypeError("ResponseTimeTracker requires an ObservabilityRuntime.")
		if (
			store is None
			or not callable(getattr(store, "record", None))
			or not callable(getattr(store, "snapshot", None))
		):
			raise TypeError("ResponseTimeTracker requires a ResponseTimeStore.")
		if not callable(clock):
			raise TypeError("ResponseTimeTracker requires a callable clock.")
		self._runtime = runtime
		self._store = store
		self._clock = clock

	def start_request(self, *, clock: Callable[[], float] | None = None) -> None:
		active_clock = clock or self._clock
		self._runtime.remember_start(active_clock(), self._runtime.current_company())

	def finish_request(
		self,
		*,
		request_path: str = "",
		clock: Callable[[], float] | None = None,
		status_code: int | None = None,
	) -> float | None:
		started_at, started_company = self._runtime.read_start()
		if started_at is None:
			return None
		if isinstance(status_code, int) and not isinstance(status_code, bool):
			self._count_response(request_path, started_company, status_code)
		current_user = self._runtime.current_user()
		if not current_user or current_user == "Guest":
			return None
		command, runtime_path = self._runtime.active_command_and_path()
		effective_path = request_path or runtime_path
		if command in SIGN_IN_COMMANDS or (effective_path and SIGN_IN_PATH.fullmatch(effective_path)):
			return None
		active_clock = clock or self._clock
		duration_ms = max(0.0, (active_clock() - started_at) * 1000.0)
		if not self._runtime.has_cross_site_session():
			resolved_company = self._runtime.current_company() or started_company
			if (
				resolved_company
				and (not started_company or started_company == resolved_company)
				and command not in SELF_READ_COMMANDS
				and not (effective_path and SELF_READ_PATH.fullmatch(effective_path))
			):
				self._store.record(RequestMeasurement(company=resolved_company, duration_ms=duration_ms))
		return duration_ms

	def _count_response(self, request_path: str, started_company: str, status_code: int) -> None:
		"""CC-P193: every finished response of the company counts, guests and sign-in included."""
		command, runtime_path = self._runtime.active_command_and_path()
		effective_path = request_path or runtime_path
		if command in SELF_READ_COMMANDS or (effective_path and SELF_READ_PATH.fullmatch(effective_path)):
			return
		if self._runtime.has_cross_site_session():
			return
		company = self._runtime.current_company() or started_company
		if not company or (started_company and started_company != company):
			return
		self._store.record_status(company, status_code >= SERVER_ERROR_STATUS)

	def current_company(self) -> str:
		"""Return the server-resolved company of the active site, or an empty string."""
		return self._runtime.current_company()

	def status_counts(self, company: str) -> CompanyStatusCounts:
		"""CC-P193: finished and 5xx response counts of `company`."""
		return self._store.status_counts(company)

	def record_duration(self, company: str, duration_ms: float) -> RequestMeasurement:
		measurement = RequestMeasurement(company=company, duration_ms=duration_ms)
		self._store.record(measurement)
		return measurement

	def summarize_company(self, company: str) -> CompanyResponseSummary:
		bucket = self._store.snapshot(company)
		if bucket.request_count == 0:
			return CompanyResponseSummary(
				company=bucket.company,
				request_count=0,
				last_duration_ms=None,
				total_duration_ms=0.0,
				average_duration_ms=None,
				max_duration_ms=None,
				p95_ms=None,
				durations_ms=(),
			)
		rounded_samples = tuple(round(sample, 1) for sample in bucket.durations_ms)
		raw_p95 = nearest_percentile(bucket.durations_ms, 95)
		return CompanyResponseSummary(
			company=bucket.company,
			request_count=bucket.request_count,
			last_duration_ms=round(bucket.last_duration_ms, 1)
			if bucket.last_duration_ms is not None
			else None,
			total_duration_ms=round(bucket.total_duration_ms, 1),
			average_duration_ms=round(bucket.total_duration_ms / bucket.request_count, 1),
			max_duration_ms=round(bucket.max_duration_ms, 1) if bucket.max_duration_ms is not None else None,
			p95_ms=round(raw_p95, 1) if raw_p95 is not None else None,
			durations_ms=rounded_samples,
		)

	def authorize_reader(self, parameters: Mapping[str, object] | None = None) -> str:
		current_user = self._runtime.current_user()
		if not current_user or current_user == "Guest":
			self._runtime.deny_permission("Sign in is required to read response times.")
		if self._runtime.has_cross_site_session():
			self._runtime.deny_permission("This session belongs to another company site.")
		if parameters:
			supplied_fields = set(parameters)
			if supplied_fields & FOREIGN_SELECTOR_FIELDS:
				self._runtime.deny_permission(
					"Company response times belong only to the active company site."
				)
			self._runtime.deny_validation("Response time query accepts no parameters.")
		if current_user != "Administrator" and not (self._runtime.current_roles() & ALLOWED_READER_ROLES):
			self._runtime.deny_permission("Only a company administrator may read response times.")
		if not self._runtime.current_company():
			self._runtime.deny_permission("No company site is active for this request.")
		return current_user

	def read_current_company_summary(self) -> dict[str, object]:
		company = self._runtime.current_company()
		if not company:
			self._runtime.deny_permission("No company site is active for this request.")
		return self.summarize_company(company).as_dict()

	def clear(self, company: str | None = None) -> None:
		self._store.clear(company)


_SHARED_FALLBACK_STORE = InMemoryResponseTimeStore()
_DEFAULT_TRACKER = ResponseTimeTracker(
	runtime=FrappeObservabilityRuntime(),
	store=FrappeResponseTimeStore(fallback_store=_SHARED_FALLBACK_STORE),
	clock=perf_counter,
)


def default_tracker() -> ResponseTimeTracker:
	"""Return the production response-time tracker wired to Frappe runtime and store."""
	return _DEFAULT_TRACKER


def authorize_reader(parameters: Mapping[str, object] | None = None) -> str:
	"""Verify company, session and role permissions for reading the active company summary."""
	return default_tracker().authorize_reader(parameters)


def read_current_company_summary() -> dict[str, object]:
	"""Return the calculated response-time summary dictionary for the active company."""
	return default_tracker().read_current_company_summary()
