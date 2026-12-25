"""Site-local Marketplace plan, billing-period quota and application feature decisions."""

import calendar
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import wraps
from time import time
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
import requests

CACHE_SECONDS = 60
DEFAULT_TIME_ZONE = "Europe/Istanbul"
QUOTA_KEY_SECONDS = 95 * 24 * 60 * 60
_CACHE_PREFIX = "platform_core:subscription"
_GENERATION_KEY = f"{_CACHE_PREFIX}:generation"
_QUOTA_PREFIX = f"{_CACHE_PREFIX}:quota"
_QUOTA_EVENT_PREFIX = f"{_CACHE_PREFIX}:quota_event"
_KEY_PART = re.compile(r"[^\s:]+")
# Frappe skips validation hooks for these site maintenance steps only.
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
_PRESS_METHOD = "/api/method/press.api.developer.marketplace.get_subscription_info"


class MissingServiceError(TypeError):
	"""Raised when a required service dependency is omitted from a constructor."""


class Clock(Protocol):
	"""Time source returning a time zone-aware instant."""

	def now(self) -> datetime: ...


class SystemClock:
	"""Production clock returning the current UTC instant."""

	def now(self) -> datetime:
		return datetime.fromtimestamp(time(), tz=UTC)


class UsageStore(Protocol):
	"""Counter persistence contract for period-scoped quota keys."""

	def read_count(self, key: str) -> int: ...

	def add_count(self, key: str, units: int, *, expires_in_sec: int | None = None) -> int: ...

	def claim_event(self, key: str, *, expires_in_sec: int | None = None) -> bool: ...


class CacheUsageStore:
	"""Quota counter store backed by the tenant site's cache service."""

	def __init__(self, cache) -> None:
		atomic = all(callable(getattr(cache, method, None)) for method in ("get", "incrby", "make_key"))
		basic = all(callable(getattr(cache, method, None)) for method in ("get_value", "set_value"))
		if cache is None or not (atomic or basic):
			raise MissingServiceError("CacheUsageStore needs a cache service.")
		self._cache = cache
		self._atomic = atomic

	def read_count(self, key: str) -> int:
		if self._atomic:
			raw_count = self._cache.get(self._cache.make_key(key))
			return 0 if raw_count is None else int(raw_count)
		stored = self._cache.get_value(key, use_local_cache=False)
		return 0 if stored is None else int(stored)

	def add_count(self, key: str, units: int, *, expires_in_sec: int | None = None) -> int:
		if self._atomic:
			redis_key = self._cache.make_key(key)
			updated = int(self._cache.incrby(redis_key, units))
			if expires_in_sec and updated == units and callable(getattr(self._cache, "expire", None)):
				self._cache.expire(redis_key, expires_in_sec)
			return updated
		updated = self.read_count(key) + units
		self._cache.set_value(key, updated, expires_in_sec=expires_in_sec)
		return updated

	def claim_event(self, key: str, *, expires_in_sec: int | None = None) -> bool:
		if self._atomic and callable(getattr(self._cache, "set", None)):
			return bool(self._cache.set(self._cache.make_key(key), "1", ex=expires_in_sec, nx=True))
		if self._cache.get_value(key, use_local_cache=False) is not None:
			return False
		self._cache.set_value(key, 1, expires_in_sec=expires_in_sec)
		return True


@dataclass(frozen=True, slots=True)
class BillingPeriod:
	"""One calendar billing period for a tenant application."""

	code: str
	start: date
	next_start: date
	time_zone: str


def _anchor_date(year: int, month: int, anchor_day: int) -> date:
	last_day = calendar.monthrange(year, month)[1]
	return date(year, month, min(anchor_day, last_day))


def _shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
	month_index = (year * 12 + (month - 1)) + offset
	return month_index // 12, (month_index % 12) + 1


class BillingCalendar:
	"""Calculate active billing periods and rollovers directly from the calendar."""

	def __init__(self, time_zone: str = DEFAULT_TIME_ZONE, *, anchor_day: int = 1) -> None:
		if not isinstance(time_zone, str) or not time_zone:
			raise ValueError("BillingCalendar needs a valid time zone name.")
		try:
			self._zone = ZoneInfo(time_zone)
		except (ZoneInfoNotFoundError, ValueError, TypeError) as error:
			raise ValueError(f"Unknown time zone: {time_zone!r}") from error
		if type(anchor_day) is not int or not 1 <= anchor_day <= 31:
			raise ValueError("anchor_day must be an integer between 1 and 31.")
		self._time_zone = time_zone
		self._anchor_day = anchor_day

	def calendar_date(self, moment: datetime | date | str) -> date:
		if type(moment) is date:
			return moment
		if isinstance(moment, str):
			if len(moment) == 10:
				return date.fromisoformat(moment)
			parsed = datetime.fromisoformat(moment)
			if parsed.utcoffset() is None:
				raise ValueError("Timestamp must include a time zone offset.")
			return parsed.astimezone(self._zone).date()
		if isinstance(moment, datetime):
			if moment.utcoffset() is None:
				raise ValueError("Instant must carry a time zone.")
			return moment.astimezone(self._zone).date()
		raise TypeError("Moment must be a date, aware datetime or ISO text.")

	def period_for(self, moment: datetime | date | str) -> BillingPeriod:
		day = self.calendar_date(moment)
		candidate_start = _anchor_date(day.year, day.month, self._anchor_day)
		if day >= candidate_start:
			start = candidate_start
			next_year, next_month = _shift_month(day.year, day.month, 1)
			next_start = _anchor_date(next_year, next_month, self._anchor_day)
		else:
			prev_year, prev_month = _shift_month(day.year, day.month, -1)
			start = _anchor_date(prev_year, prev_month, self._anchor_day)
			next_start = candidate_start
		code = f"{start.year:04d}-{start.month:02d}" if self._anchor_day == 1 else start.isoformat()
		return BillingPeriod(code=code, start=start, next_start=next_start, time_zone=self._time_zone)


def _check_key_part(part: str, label: str) -> str:
	if not isinstance(part, str) or not _KEY_PART.fullmatch(part):
		raise ValueError(f"Invalid {label} for quota usage key.")
	return part


def usage_key(site: str, app: str, feature: str, period: BillingPeriod | str) -> str:
	"""Build the tenant quota usage key with the billing period segment (CC-167)."""
	period_code = period.code if isinstance(period, BillingPeriod) else period
	checked_site = _check_key_part(site, "site")
	checked_app = _check_key_part(app, "app")
	checked_feature = _check_key_part(feature, "feature")
	checked_period = _check_key_part(period_code, "period")
	return f"{_QUOTA_PREFIX}:{checked_site}:{checked_app}:{checked_feature}:{checked_period}"


@dataclass(frozen=True, slots=True)
class UsageEvent:
	"""One quota usage event carrying the time it occurred."""

	app: str
	feature: str
	occurred_at: datetime | date | str
	units: int = 1
	event_id: str | None = None


@dataclass(frozen=True, slots=True)
class QuotaSnapshot:
	"""Period-scoped quota state for one tenant application feature."""

	site: str
	app: str
	feature: str
	period: str
	period_start: str
	next_period_start: str
	usage_key: str
	used: int
	limit: int | None
	remaining: int | None
	exceeded: bool


def _settings() -> dict:
	return frappe.conf.get("platform_subscriptions", {})


def _generation() -> str:
	return frappe.cache.get_value(_GENERATION_KEY, use_local_cache=False) or "initial"


def _cache_key(app: str, generation: str) -> str:
	return f"{_CACHE_PREFIX}:{generation}:{app}"


def subscription_update_hook() -> None:
	"""Invalidate the site snapshot after a trusted subscription/configuration change."""
	previous = _generation()
	frappe.cache.set_value(_GENERATION_KEY, uuid4().hex)
	for app in _settings():
		frappe.cache.delete_value(_cache_key(app, previous))


def meta_changed(doc=None, method=None, *event_args, **event_kwargs) -> None:
	frappe.db.after_commit.add(subscription_update_hook)


def _fetch_plan(app: str) -> tuple[str | None, bool, bool] | None:
	base = frappe.conf.get("press_subscription_url")
	secret = frappe.conf.get(f"sk_{app}")
	if not base or not secret:
		return None

	try:
		url = urlsplit(base)
		if url.scheme != "https" or not url.hostname or url.username or url.password:
			return None
		if url.query or url.fragment or url.path not in {"", "/"}:
			return None
		response = requests.post(
			base.rstrip("/") + _PRESS_METHOD,
			json={"secret_key": secret},
			timeout=3,
			allow_redirects=False,
		)
		if response.status_code == 401:
			# Press accepts the subscription key only while its Subscription is enabled.
			return None, False, True
		if response.status_code != 200:
			return None
		payload = response.json()
	except (requests.RequestException, ValueError):
		return None

	subscription_info = payload.get("message") if isinstance(payload, dict) else None
	if not isinstance(subscription_info, dict):
		return None
	# Marketplace subscriptions may omit site. In that case Press identifies the
	# tenant through the app-specific key it placed in this site's configuration.
	if (
		subscription_info.get("site") not in (None, "", frappe.local.site)
		or subscription_info.get("document_name") != app
	):
		return None
	plan = subscription_info.get("plan")
	enabled = subscription_info.get("enabled")
	if not isinstance(plan, str) or not plan or enabled not in (0, 1):
		return None
	return plan, bool(enabled), not enabled


def _plan_snapshot(app: str) -> tuple[str | None, bool, bool]:
	generation = _generation()
	key = _cache_key(app, generation)
	snapshot = frappe.cache.get_value(key, expires=True, use_local_cache=False)
	if snapshot is None:
		snapshot = _fetch_plan(app)
		if _generation() != generation:
			# A fetch crossing an invalidation cannot grant access.
			return None, False, False
		ttl = CACHE_SECONDS if snapshot is not None else 5
		snapshot = snapshot or (None, False, False)
		frappe.cache.set_value(key, snapshot, expires_in_sec=ttl)
	return snapshot


def _trial_ended(app: str, settings: dict, plan: str | None) -> bool:
	trial_plan = settings.get("trial_plan")
	if trial_plan and plan and plan != trial_plan:
		return False
	deadline = settings.get("trial_ends_at")
	if deadline is not None:
		return type(deadline) not in (int, float) or not time() < deadline

	# Press writes this shared config entry for prepaid trials. Bind it to the app.
	subscription = frappe.conf.get("subscription") or {}
	secret = frappe.conf.get(f"sk_{app}")
	expiry = subscription.get("expiry")
	if not secret or subscription.get("secret_key") != secret or expiry is None:
		return False
	try:
		expiry_time = datetime.fromisoformat(expiry)
		if expiry_time.tzinfo is None:
			expiry_time = expiry_time.replace(tzinfo=ZoneInfo(frappe.utils.get_system_timezone()))
		return time() >= expiry_time.timestamp()
	except (TypeError, ValueError, OverflowError, ZoneInfoNotFoundError):
		return True


def _plan_quota_limit(plan_rules, feature: str) -> tuple[bool, int | None]:
	if not isinstance(plan_rules, dict) or "quotas" not in plan_rules:
		return False, None
	quotas = plan_rules.get("quotas")
	if not isinstance(quotas, dict):
		return True, None
	if feature not in quotas:
		return False, None
	limit = quotas.get(feature)
	if type(limit) is not int or limit < 0:
		return True, None
	return True, limit


def _declares_quota(settings: dict | None, feature: str) -> bool:
	plans = settings.get("plans") if isinstance(settings, dict) else None
	if not isinstance(plans, dict):
		return False
	return any(
		isinstance(rules, dict)
		and "quotas" in rules
		and (not isinstance(rules.get("quotas"), dict) or feature in rules["quotas"])
		for rules in plans.values()
	)


def _site_timezone() -> str:
	timezone_reader = getattr(getattr(frappe, "utils", None), "get_system_timezone", None)
	if callable(timezone_reader):
		configured = timezone_reader()
		if isinstance(configured, str) and configured:
			return configured
	return DEFAULT_TIME_ZONE


def _billing_day(app: str) -> int:
	app_settings = _settings().get(app)
	day = app_settings.get("billing_day", 1) if isinstance(app_settings, dict) else 1
	if type(day) is not int or not 1 <= day <= 31:
		return 1
	return day


def _base_decision(app: str, feature: str, operation: str) -> tuple[dict, dict | None]:
	settings = _settings().get(app)
	installed = app in frappe.get_installed_apps(_ensure_on_bench=True)
	managed = settings is not None and installed
	plan, subscribed, suspended = _plan_snapshot(app) if managed else (None, False, False)
	settings = settings or {}
	enabled = managed and settings.get("enabled") is True
	plans = settings.get("plans") if isinstance(settings, dict) else None
	plan_rules = plans.get(plan) if isinstance(plans, dict) else None
	trial_ended = managed and _trial_ended(app, settings, plan)
	read_only = bool(
		managed and (trial_ended or (isinstance(plan_rules, dict) and plan_rules.get("read_only")))
	)
	# A cached plan cannot grant access after suspension or a rejected subscription key.
	entitled = bool(
		enabled
		and subscribed
		and isinstance(plan_rules, dict)
		and feature in (plan_rules.get("features") or ())
	)

	# Export still needs the application's ordinary session and record checks.
	operations = {
		"read": entitled,
		"write": entitled and not read_only,
		"export": managed,
	}
	read_only_reason = None
	if managed and suspended:
		read_only_reason = "suspended"
	elif trial_ended:
		read_only_reason = "trial_ended"
	elif read_only:
		read_only_reason = "plan"

	return (
		{
			"allowed": operations.get(operation, False),
			"operations": operations,
			"read_only_reason": read_only_reason,
			"plan": plan,
			"state": {
				"installed": installed,
				"subscribed": subscribed,
				"enabled": enabled,
				"suspended": suspended,
				"read_only": read_only,
			},
		},
		plan_rules if isinstance(plan_rules, dict) else None,
	)


class QuotaUsageService:
	"""Measure and enforce tenant feature quotas isolated by calendar billing period."""

	def __init__(
		self,
		clock: Clock,
		store: UsageStore,
		*,
		calendar: BillingCalendar | None = None,
	) -> None:
		if clock is None or not callable(getattr(clock, "now", None)):
			raise MissingServiceError("QuotaUsageService needs a clock service.")
		if store is None or not (
			callable(getattr(store, "read_count", None))
			and callable(getattr(store, "add_count", None))
			and callable(getattr(store, "claim_event", None))
		):
			raise MissingServiceError("QuotaUsageService needs a usage store.")
		if calendar is not None and not isinstance(calendar, BillingCalendar):
			raise MissingServiceError("QuotaUsageService needs a BillingCalendar instance.")
		self._clock = clock
		self._store = store
		self._calendar = calendar

	def current_instant(self) -> datetime:
		instant = self._clock.now()
		if not isinstance(instant, datetime) or instant.utcoffset() is None:
			raise ValueError("The clock must return a time zone-aware datetime.")
		return instant

	def _calendar_for(self, app: str) -> BillingCalendar:
		if self._calendar is not None:
			return self._calendar
		return BillingCalendar(time_zone=_site_timezone(), anchor_day=_billing_day(app))

	@staticmethod
	def _current_site() -> str:
		site = getattr(getattr(frappe, "local", None), "site", None)
		return _check_key_part(site, "site")

	@staticmethod
	def _build_snapshot(
		site: str,
		app: str,
		feature: str,
		period: BillingPeriod,
		key: str,
		used: int,
		has_quota: bool,
		limit: int | None,
	) -> QuotaSnapshot:
		remaining = max(0, limit - used) if (has_quota and limit is not None) else None
		exceeded = bool(has_quota and (limit is None or used >= limit))
		return QuotaSnapshot(
			site=site,
			app=app,
			feature=feature,
			period=period.code,
			period_start=period.start.isoformat(),
			next_period_start=period.next_start.isoformat(),
			usage_key=key,
			used=used,
			limit=limit,
			remaining=remaining,
			exceeded=exceeded,
		)

	def status(
		self,
		app: str,
		feature: str,
		*,
		at: datetime | date | str | None = None,
	) -> QuotaSnapshot:
		site = self._current_site()
		billing_calendar = self._calendar_for(app)
		target_moment = self.current_instant() if at is None else at
		period = billing_calendar.period_for(target_moment)
		key = usage_key(site, app, feature, period)
		used = self._store.read_count(key)
		_decision_map, plan_rules = _base_decision(app, feature, "write")
		has_quota, limit = _plan_quota_limit(plan_rules, feature)
		return self._build_snapshot(site, app, feature, period, key, used, has_quota, limit)

	def _increment_checked(
		self,
		site: str,
		app: str,
		feature: str,
		period: BillingPeriod,
		limit: int | None,
		units: int,
	) -> QuotaSnapshot:
		if limit is None:
			raise frappe.PermissionError(frappe._("The plan quota for this period has been reached."))
		key = usage_key(site, app, feature, period)
		if limit == 0 or self._store.read_count(key) + units > limit:
			raise frappe.PermissionError(frappe._("The plan quota for this period has been reached."))
		updated = self._store.add_count(key, units, expires_in_sec=QUOTA_KEY_SECONDS)
		if updated > limit:
			self._store.add_count(key, -units, expires_in_sec=QUOTA_KEY_SECONDS)
			raise frappe.PermissionError(frappe._("The plan quota for this period has been reached."))
		return self._build_snapshot(site, app, feature, period, key, updated, True, limit)

	def consume(self, app: str, feature: str, *, units: int = 1) -> QuotaSnapshot | None:
		if type(units) is not int or units <= 0:
			raise ValueError("Quota units must be a positive integer.")
		base, plan_rules = _base_decision(app, feature, "write")
		if not base["allowed"]:
			raise frappe.PermissionError(frappe._("This feature is unavailable for this action."))
		has_quota, limit = _plan_quota_limit(plan_rules, feature)
		if not has_quota:
			return None
		site = self._current_site()
		period = self._calendar_for(app).period_for(self.current_instant())
		return self._increment_checked(site, app, feature, period, limit, units)

	def record_event(self, event: UsageEvent) -> QuotaSnapshot:
		if not isinstance(event, UsageEvent):
			raise TypeError("record_event expects a UsageEvent instance.")
		if type(event.units) is not int or event.units <= 0:
			raise ValueError("Quota units must be a positive integer.")
		base, plan_rules = _base_decision(event.app, event.feature, "read")
		if not base["allowed"]:
			raise frappe.PermissionError(frappe._("This feature is unavailable for this action."))
		site = self._current_site()
		billing_calendar = self._calendar_for(event.app)
		current_period = billing_calendar.period_for(self.current_instant())
		event_period = billing_calendar.period_for(event.occurred_at)
		if event_period.start > current_period.start:
			raise ValueError("Usage event timestamp cannot belong to a future billing period.")
		key = usage_key(site, event.app, event.feature, event_period)
		has_quota, limit = _plan_quota_limit(plan_rules, event.feature)
		if event.event_id is not None:
			checked_event = _check_key_part(event.event_id, "event_id")
			dedup_key = (
				f"{_QUOTA_EVENT_PREFIX}:{site}:{event.app}:{event.feature}:"
				f"{event_period.code}:{checked_event}"
			)
			if not self._store.claim_event(dedup_key, expires_in_sec=QUOTA_KEY_SECONDS):
				used = self._store.read_count(key)
				return self._build_snapshot(
					site, event.app, event.feature, event_period, key, used, has_quota, limit
				)
		if event_period.start == current_period.start and has_quota:
			if not base["operations"]["write"]:
				raise frappe.PermissionError(frappe._("This feature is unavailable for this action."))
			return self._increment_checked(site, event.app, event.feature, event_period, limit, event.units)
		updated = self._store.add_count(key, event.units, expires_in_sec=QUOTA_KEY_SECONDS)
		return self._build_snapshot(
			site, event.app, event.feature, event_period, key, updated, has_quota, limit
		)


def quota_service() -> QuotaUsageService:
	"""Build the production quota usage service with the system clock and site cache."""
	return QuotaUsageService(SystemClock(), CacheUsageStore(frappe.cache))


def quota_status(
	app: str,
	feature: str,
	*,
	at: datetime | date | str | None = None,
) -> QuotaSnapshot:
	"""Read the period-scoped quota state of one application feature."""
	return quota_service().status(app, feature, at=at)


def record_usage_event(
	app: str,
	feature: str,
	*,
	occurred_at: datetime | date | str,
	units: int = 1,
	event_id: str | None = None,
) -> QuotaSnapshot:
	"""Record an asynchronous or late-arriving usage event in its own billing period."""
	return quota_service().record_event(
		UsageEvent(app=app, feature=feature, occurred_at=occurred_at, units=units, event_id=event_id)
	)


def consume_module_action(app: str, action: str) -> QuotaSnapshot | None:
	"""Consume one quota unit when a dispatched module action is metered in platform_subscriptions."""
	settings = _settings().get(app)
	if not _declares_quota(settings, action):
		return None
	return quota_service().consume(app, action)


def record_module_event(event) -> QuotaSnapshot | None:
	"""Record a committed module event in the billing period of its occurred_at timestamp."""
	app = getattr(event, "module", None)
	feature = getattr(event, "name", None)
	if not isinstance(app, str) or not isinstance(feature, str):
		return None
	settings = _settings().get(app)
	if not _declares_quota(settings, feature):
		return None
	payload = getattr(event, "payload", None) or {}
	service = quota_service()
	occurred_at = payload.get("occurred_at") if "occurred_at" in payload else service.current_instant()
	raw_event_id = payload.get("event_id")
	if raw_event_id is not None and not isinstance(raw_event_id, str):
		raise ValueError("event_id must be text.")
	return service.record_event(
		UsageEvent(app=app, feature=feature, occurred_at=occurred_at, event_id=raw_event_id)
	)


def _decision(app: str, feature: str, operation: str) -> dict:
	decision, plan_rules = _base_decision(app, feature, operation)
	has_quota, _limit = _plan_quota_limit(plan_rules, feature)
	if has_quota and decision["operations"]["write"]:
		if quota_service().status(app, feature).exceeded:
			decision["operations"]["write"] = False
			decision["allowed"] = decision["operations"].get(operation, False)
	return decision


def has_feature(app: str, feature: str, *, operation: str = "write") -> bool:
	"""Check the application gate. This is independent of record permissions."""
	return _decision(app, feature, operation)["allowed"]


def require_feature(app: str, feature: str, *, operation: str = "write"):
	"""Apply the gate to a server action before running its existing handler."""

	def decorate(function):
		@wraps(function)
		def guarded(*args, **kwargs):
			base, plan_rules = _base_decision(app, feature, operation)
			if not base["allowed"]:
				raise frappe.PermissionError(frappe._("This feature is unavailable for this action."))
			if operation == "write" and _plan_quota_limit(plan_rules, feature)[0]:
				quota_service().consume(app, feature)
			return function(*args, **kwargs)

		return guarded

	return decorate


def guard_document(doc, method=None, *args, **kwargs) -> None:
	"""Refuse a record write while the record type's application is not writable.

	`platform_subscriptions.<app>.doctypes` maps a record type to its feature. Deletion is not
	gated: retention jobs and personal data erasure must work in a read-only application.
	"""
	if any(getattr(frappe.flags, flag, False) for flag in _MAINTENANCE_FLAGS):
		return
	for app, settings in _settings().items():
		feature = (settings.get("doctypes") or {}).get(doc.doctype)
		if not feature:
			continue
		base, plan_rules = _base_decision(app, feature, "write")
		if not base["allowed"]:
			raise frappe.PermissionError(
				frappe._("This application is read-only. Upgrade the plan to change records.")
			)
		if _plan_quota_limit(plan_rules, feature)[0]:
			quota_service().consume(app, feature)


# Only the current site's plan and application flags are exposed.
@frappe.whitelist(methods=["GET"])
def feature_decision(app: str, feature: str, operation: str = "write") -> dict:
	"""Return the same application decision used by server-side feature guards."""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to check feature access."))
	doctype = (_settings().get(app) or {}).get("permission_doctype")
	if not doctype:
		raise frappe.PermissionError(frappe._("Feature status is unavailable for this app."))
	if not frappe.has_permission(doctype, ptype="read", print_logs=False):
		frappe.throw(frappe._("You cannot read this app's records."), frappe.PermissionError)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return _decision(app, feature, operation)


def plan_state(app: str) -> dict:
	"""Return the site's plan and the five app states without a feature check (G-92).

	Trusted server code only. It applies no session or record permission.
	"""
	decision = _decision(app, "", "read")
	return {"plan": decision["plan"], "state": decision["state"]}
