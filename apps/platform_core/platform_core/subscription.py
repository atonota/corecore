"""Site-local Marketplace plan, billing-period quota and application feature decisions."""

import calendar
import math
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from hashlib import sha256
from time import time
from types import MappingProxyType
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
import requests
from frappe.rate_limiter import rate_limit

from platform_core import quota_counter
from platform_core.observability.request_id import outbound_headers

_CENT = Decimal("0.01")

CACHE_SECONDS = 60
DEFAULT_TIMEZONE = "Europe/Istanbul"
DEFAULT_TIME_ZONE = DEFAULT_TIMEZONE
QUOTA_KEY_SECONDS = 95 * 24 * 60 * 60
_CACHE_PREFIX = "platform_core:subscription"
_GENERATION_KEY = f"{_CACHE_PREFIX}:generation"
_APPLIED_EVENT_PREFIX = f"{_CACHE_PREFIX}:applied_event"
_QUOTA_PREFIX = f"{_CACHE_PREFIX}:quota"
_QUOTA_EVENT_PREFIX = f"{_CACHE_PREFIX}:quota_event"
_CORE_MODULE_APPS = frozenset({"frappe", "platform_core"})
_SHELL_PERMISSION_VERSION_KEY = "platform_core:shell:permission_version"
_WORKSPACE_SYNC_STATE = threading.local()
_KEY_PART = re.compile(r"[^\s:]+")
# Frappe skips validation hooks for these site maintenance steps only.
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
_PRESS_METHOD = "/api/method/press.api.developer.marketplace.get_subscription_info"
# CC-165: the site-local plan of an app that Press does not bill, keyed by app name.
ASSIGNMENTS_KEY = "platform_plan_assignments"
# CC-170: same limit as the other provider notices on this site. It is not a Press figure.
NOTICE_RATE_LIMIT = 300
_START_KEYS = ("starts_at", "starts_on", "valid_from")
_END_KEYS = ("ends_at", "ends_on", "valid_until")
_CALENDAR_DAY_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


@dataclass(frozen=True, slots=True)
class PlanSnapshot:
	"""Site-bound subscription state of one application."""

	plan: str | None
	subscribed: bool
	suspended: bool
	payment_due_at: float | None = None
	due_invalid: bool = False
	access_ends_at: float | None = None


class SubscriptionGateClock:
	"""Production clock for subscription and grace period checks."""

	def now(self) -> float:
		return float(time())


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

	def reserve_count(self, key: str, units: int, limit: int) -> int | None:
		"""Add `units` while the total stays within `limit`. Return the new total, or None."""


class CacheUsageStore:
	"""Quota counter store backed by the tenant site's cache service.

	The tenant cache keeps nothing on disk. Production uses `DatabaseUsageStore` (CC-P179).
	"""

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

	def reserve_count(self, key: str, units: int, limit: int) -> int | None:
		if self.read_count(key) + units > limit:
			return None
		updated = self.add_count(key, units, expires_in_sec=QUOTA_KEY_SECONDS)
		if updated > limit:
			self.add_count(key, -units, expires_in_sec=QUOTA_KEY_SECONDS)
			return None
		return updated


class DatabaseUsageStore:
	"""Period quota counters kept in the site database (CC-P179).

	A reservation locks the counter row, so two requests cannot both take the last unit. The cache
	only speeds up reads and is rebuilt from the row after a restart. Rows do not expire, because a
	period's usage is a billing record. `expires_in_sec` is accepted for the UsageStore contract.
	"""

	def __init__(self, counter) -> None:
		methods = ("used", "reserve", "add", "claim")
		if counter is None or not all(callable(getattr(counter, method, None)) for method in methods):
			raise MissingServiceError("DatabaseUsageStore needs a durable counter.")
		self._counter = counter

	def read_count(self, key: str) -> int:
		return self._counter.used(key)

	def add_count(self, key: str, units: int, *, expires_in_sec: int | None = None) -> int:
		return self._counter.add(key, units)

	def claim_event(self, key: str, *, expires_in_sec: int | None = None) -> bool:
		return self._counter.claim(key)

	def reserve_count(self, key: str, units: int, limit: int) -> int | None:
		return self._counter.reserve(key, units, limit)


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
	configured = frappe.conf.get("platform_subscriptions", {})
	return configured if isinstance(configured, dict) else {}


def in_rollout(app: str, feature: str) -> bool:
	"""Return whether this company may use a feature that opens step by step.

	Each company has its own site, so the site name is the company identity. The list lives in
	`platform_rollouts.<app>.<feature>` as `{"enabled": true, "companies": [site, ...]}`. A
	feature without an entry is not staged. Setting `enabled` to false closes the feature for
	every company on the next request. Unclear settings close the feature.
	"""
	rollouts = frappe.conf.get("platform_rollouts") or {}
	if not isinstance(rollouts, dict):
		return False
	if app not in rollouts:
		return True
	app_rollouts = rollouts[app]
	if not isinstance(app_rollouts, dict):
		return False
	if feature not in app_rollouts:
		return True
	entry = app_rollouts[feature]
	if not isinstance(entry, dict) or entry.get("enabled") is not True:
		return False
	companies = entry.get("companies")
	if not isinstance(companies, list) or not all(isinstance(c, str) for c in companies):
		return False
	return frappe.local.site in companies


def _generation() -> str:
	return frappe.cache.get_value(_GENERATION_KEY, use_local_cache=False) or "initial"


def _cache_key(app: str, generation: str) -> str:
	# A snapshot taken before a last-minute cancellation cannot cross Turkish midnight.
	day = datetime.fromtimestamp(time(), ZoneInfo("Europe/Istanbul")).date()
	return f"{_CACHE_PREFIX}:{generation}:{app}:{day}"


def subscription_update_hook() -> None:
	"""Invalidate the site snapshot and refresh module workspace visibility after a plan change.

	Press writes a plan change to `platform_plan_events.<app>` and clears the site cache. A newer
	event refreshes the capability snapshot at once, so an upgrade opens in the same session.
	"""
	previous = _generation()
	frappe.cache.set_value(_GENERATION_KEY, uuid4().hex)
	for app in _settings():
		frappe.cache.delete_value(_cache_key(app, previous))
	events = frappe.conf.get("platform_plan_events") or {}
	if isinstance(events, dict):
		for app, event in events.items():
			_record_plan_event(app, event)
	_sync_managed_workspaces()


def _event_version(event) -> tuple[str, int] | None:
	if not isinstance(event, dict):
		return None
	plan = event.get("plan")
	version = event.get("version")
	if not isinstance(plan, str) or not plan or type(version) is not int or version < 1:
		return None
	return plan, version


def _record_plan_event(app: str, event) -> bool:
	parsed = _event_version(event)
	if parsed is None or app not in _settings():
		return False
	plan, version = parsed
	key = f"{_APPLIED_EVENT_PREFIX}:{app}"
	applied = frappe.cache.get_value(key, use_local_cache=False)
	if isinstance(applied, dict) and type(applied.get("version")) is int and version <= applied["version"]:
		return False
	frappe.cache.set_value(key, {"plan": plan, "version": version})
	frappe.cache.set_value(_cache_key(app, _generation()), (plan, True, False), expires_in_sec=CACHE_SECONDS)
	return True


def apply_plan_event(app: str, event) -> bool:
	"""Apply a trusted Press plan event when its version is newer than the applied one.

	An older or repeated event changes nothing, so a delayed event cannot roll the plan back.
	Trusted server code only. Press is still read again when the snapshot expires.
	"""
	if not _record_plan_event(app, event):
		return False
	_sync_managed_workspaces(app)
	return True


def applied_plan_version(app: str) -> int | None:
	"""Return the version of the last plan event applied for this site and app."""
	applied = frappe.cache.get_value(f"{_APPLIED_EVENT_PREFIX}:{app}", use_local_cache=False)
	return applied.get("version") if isinstance(applied, dict) else None


def meta_changed(doc=None, method=None, *event_args, **event_kwargs) -> None:
	frappe.db.after_commit.add(subscription_update_hook)


def _press_info(app: str, post_request=None) -> dict | None:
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
		post_callable = post_request if post_request is not None else requests.post
		response = post_callable(
			base.rstrip("/") + _PRESS_METHOD,
			json={"secret_key": secret},
			headers=outbound_headers(),
			timeout=3,
			allow_redirects=False,
		)
		if response.status_code == 401:
			# Press accepts the subscription key only while its Subscription is enabled.
			return {"enabled": 0, "plan": None}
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
	# CC-20: a stopped renewal ends paid access at this exclusive Unix timestamp in seconds.
	end = subscription_info.get("access_ends_at")
	if end is not None and type(end) not in (int, float):
		return None
	return subscription_info


_PERIOD = "PLT Subscription Period"


class _SubscriptionPeriods:
	"""Store immutable Press periods in this site's database. Times are Unix seconds."""

	def __init__(self, app, settings, db, get_doc, provider):
		self.app = app
		self.initial_end = settings["period_ends_at"]
		self.db = db
		self.get_doc = get_doc
		self.provider = provider
		self.key = sha256(f"{app}:{self.initial_end}".encode()).hexdigest()

	def end(self):
		if type(self.initial_end) is not int or self.initial_end <= 0:
			return 0
		return (
			self.db.get_value(
				_PERIOD, {"subscription_key": self.key}, "period_end", order_by="period_end desc"
			)
			or self.initial_end
		)

	def renew(self, period_id):
		if not isinstance(period_id, str) or not period_id.strip() or len(period_id) > 140:
			return
		subscription_info = self.provider(self.app)
		if (
			not subscription_info
			or not subscription_info["enabled"]
			or subscription_info.get("period_id") != period_id
		):
			return
		start, end = subscription_info.get("period_start"), subscription_info.get("period_end")
		if type(start) is not int or type(end) is not int or not 0 < start < end <= 253402300799:
			return
		if start != self.end():
			return
		name = sha256(f"{self.key}:{period_id}".encode()).hexdigest()
		if self.db.get_value(_PERIOD, name, "name"):
			return
		# The primary key also handles two deliveries racing past the read.
		self.get_doc(
			{
				"doctype": _PERIOD,
				"name": name,
				"subscription_key": self.key,
				"period_id": period_id,
				"period_end": end,
			}
		).db_insert(ignore_if_duplicate=True)


def _periods(app, settings):
	return _SubscriptionPeriods(app, settings, frappe.db, frappe.get_doc, _press_info)


@frappe.whitelist(methods=["POST"])
def renew_subscription(app: str, period_id: str) -> None:
	"""Apply an operator-reported event. Only Press supplies the period boundaries."""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to renew a subscription."))
	frappe.only_for("System Manager")
	settings = _settings().get(app) or {}
	doctype = settings.get("permission_doctype")
	if (
		not doctype
		or "period_ends_at" not in settings
		or app not in frappe.get_installed_apps(_ensure_on_bench=True)
	):
		raise frappe.PermissionError(frappe._("Renewal is unavailable for this app."))
	if not frappe.has_permission(doctype, ptype="write", print_logs=False):
		frappe.throw(frappe._("You cannot change this app's records."), frappe.PermissionError)
	_periods(app, settings).renew(period_id)
	_sync_managed_workspaces(app)


def _assigned_plan(app: str) -> str | None:
	"""Return the site-local plan only while Press has no subscription key for the app."""
	if frappe.conf.get(f"sk_{app}"):
		return None
	plan = (frappe.conf.get(ASSIGNMENTS_KEY) or {}).get(app)
	return plan if isinstance(plan, str) and plan else None


def assign_free_plan() -> dict:
	"""Give each app without a plan its one free plan when the site opens (CC-165).

	`platform_subscriptions.<app>.free_plan` names the free plan. It must be a key of `plans`.
	A Press subscription key or an existing site-local assignment is never overwritten.
	"""
	assignments = dict(frappe.conf.get(ASSIGNMENTS_KEY) or {})
	added = {}
	for app, settings in _settings().items():
		free_plan = (settings or {}).get("free_plan")
		if not isinstance(free_plan, str) or free_plan not in (settings.get("plans") or {}):
			continue
		if frappe.conf.get(f"sk_{app}") or assignments.get(app):
			continue
		assignments[app] = free_plan
		added[app] = free_plan
	if added:
		from frappe.installer import update_site_config

		update_site_config(ASSIGNMENTS_KEY, assignments, validate=False)
		frappe.conf[ASSIGNMENTS_KEY] = assignments
		subscription_update_hook()
	return added


def _parse_timestamp(raw_timestamp) -> tuple[float | None, bool]:
	"""Parse a Unix timestamp in seconds or an ISO-8601 datetime text.

	Returns `(timestamp, is_invalid)`. Missing values return `(None, False)`; malformed values
	fail closed with `(None, True)`.
	"""
	if raw_timestamp is None:
		return None, False
	if type(raw_timestamp) in (int, float):
		if not math.isfinite(raw_timestamp):
			return None, True
		return float(raw_timestamp), False
	if isinstance(raw_timestamp, str) and raw_timestamp:
		try:
			parsed_time = datetime.fromisoformat(raw_timestamp)
			if parsed_time.tzinfo is None:
				parsed_time = parsed_time.replace(tzinfo=ZoneInfo(frappe.utils.get_system_timezone()))
			epoch_seconds = parsed_time.timestamp()
			if math.isfinite(epoch_seconds):
				return epoch_seconds, False
		except (AttributeError, OverflowError, TypeError, ValueError, ZoneInfoNotFoundError):
			return None, True
	return None, True


def _feature_codes(features) -> frozenset[str]:
	if not isinstance(features, (list, tuple)):
		return frozenset()
	return frozenset(code for code in features if isinstance(code, str) and code)


def _plan_grace_seconds(plan_rules: dict | None) -> tuple[int, bool]:
	"""Read `grace_period_seconds` from the plan definition. Malformed values fail closed."""
	if not isinstance(plan_rules, dict):
		return 0, False
	raw_grace = plan_rules.get("grace_period_seconds")
	if raw_grace is None:
		return 0, False
	if type(raw_grace) is not int or raw_grace < 0:
		return 0, True
	return raw_grace, False


def _decode_snapshot(cached) -> PlanSnapshot | None:
	if isinstance(cached, PlanSnapshot):
		return cached
	if isinstance(cached, tuple):
		if len(cached) == 6:
			plan, subscribed, suspended, payment_due_at, due_invalid, access_ends_at = cached
			return PlanSnapshot(
				plan, bool(subscribed), bool(suspended), payment_due_at, bool(due_invalid), access_ends_at
			)
		if len(cached) == 5:
			plan, subscribed, suspended, payment_due_at, due_invalid = cached
			return PlanSnapshot(plan, bool(subscribed), bool(suspended), payment_due_at, bool(due_invalid))
		if len(cached) == 3:
			plan, subscribed, suspended = cached
			return PlanSnapshot(plan, bool(subscribed), bool(suspended))
	return None


def _encode_snapshot(
	snapshot: PlanSnapshot,
) -> tuple[str | None, bool, bool, float | None, bool, float | None]:
	return (
		snapshot.plan,
		snapshot.subscribed,
		snapshot.suspended,
		snapshot.payment_due_at,
		snapshot.due_invalid,
		snapshot.access_ends_at,
	)


class PressSubscriptionProvider:
	"""Fetch and cache the current site's application plan from the subscription service."""

	def __init__(self, post_request=None) -> None:
		self._post_request = post_request

	def _fetch(self, app: str) -> PlanSnapshot | None:
		subscription_info = _press_info(app, self._post_request)
		if subscription_info is None:
			return None
		if subscription_info["plan"] is None:
			# Press accepts the subscription key only while its Subscription is enabled.
			return PlanSnapshot(None, False, True)
		payment_due_at, due_invalid = _parse_timestamp(subscription_info.get("payment_due_at"))
		return PlanSnapshot(
			plan=subscription_info["plan"],
			subscribed=bool(subscription_info["enabled"]),
			suspended=not subscription_info["enabled"],
			payment_due_at=payment_due_at,
			due_invalid=due_invalid,
			access_ends_at=subscription_info.get("access_ends_at"),
		)

	def snapshot(self, app: str) -> PlanSnapshot:
		# CC-165: the site-local free plan applies while Press has no subscription key for the app.
		assigned = _assigned_plan(app)
		if assigned:
			return PlanSnapshot(assigned, True, False)
		generation = _generation()
		key = _cache_key(app, generation)
		cached = _decode_snapshot(frappe.cache.get_value(key, expires=True, use_local_cache=False))
		if cached is None:
			fetched = self._fetch(app)
			if _generation() != generation:
				# A fetch crossing an invalidation cannot grant access.
				return PlanSnapshot(None, False, False)
			ttl = CACHE_SECONDS if fetched is not None else 5
			cached = fetched or PlanSnapshot(None, False, False)
			frappe.cache.set_value(key, _encode_snapshot(cached), expires_in_sec=ttl)
		return cached


class GracePeriodPolicy:
	"""Evaluate whether an overdue payment has exceeded the grace period of its plan (CC-172)."""

	def has_expired(
		self,
		settings: dict,
		plan_rules: dict | None,
		snapshot: PlanSnapshot,
		current_time: float,
	) -> bool:
		configured_due, configured_invalid = _parse_timestamp(settings.get("payment_due_at"))
		if snapshot.due_invalid or configured_invalid:
			return True
		due_candidates = [
			due_time for due_time in (snapshot.payment_due_at, configured_due) if due_time is not None
		]
		if not due_candidates:
			return False
		grace_seconds, grace_invalid = _plan_grace_seconds(plan_rules)
		if grace_invalid:
			return True
		due_at = min(due_candidates)
		if current_time < due_at:
			return False
		return not current_time < due_at + grace_seconds


def _trial_ended(app: str, settings: dict, plan: str | None, current_time: float) -> bool:
	trial_plan = settings.get("trial_plan")
	if trial_plan and plan and plan != trial_plan:
		return False
	deadline = settings.get("trial_ends_at")
	if deadline is not None:
		return type(deadline) not in (int, float) or not current_time < deadline

	# Press writes this shared config entry for prepaid trials. Bind it to the app.
	subscription = frappe.conf.get("subscription") or {}
	secret = frappe.conf.get(f"sk_{app}")
	expiry = (
		subscription.get("expiry")
		if isinstance(subscription, dict) and subscription.get("secret_key") == secret
		else None
	)
	if not secret or expiry is None:
		return False
	if not isinstance(expiry, str):
		return True
	expiry_epoch, expiry_invalid = _parse_timestamp(expiry)
	if expiry_invalid or expiry_epoch is None:
		return True
	return current_time >= expiry_epoch


def _capabilities(plan_rules) -> frozenset[str]:
	"""Read the plan's capability codes. Only a list of non-empty strings counts.

	A text value would match by substring ("report_export" in "report_export_old"), so any other
	shape grants no capability.
	"""
	return _feature_codes(plan_rules.get("features") if isinstance(plan_rules, dict) else None)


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


class SubscriptionGate:
	"""Application feature and payment grace period gate. Services arrive through `__init__`."""

	def __init__(
		self,
		provider,
		clock,
		grace_policy: GracePeriodPolicy | None = None,
	) -> None:
		if provider is None or not callable(getattr(provider, "snapshot", None)):
			raise TypeError("SubscriptionGate requires a provider with a snapshot(app) method.")
		if clock is None or not callable(getattr(clock, "now", None)):
			raise TypeError("SubscriptionGate requires a clock with a now() method.")
		self._provider = provider
		self._clock = clock
		self._grace_policy = grace_policy if grace_policy is not None else GracePeriodPolicy()

	def _current_timestamp(self) -> float:
		instant = self._clock.now()
		if isinstance(instant, datetime):
			if instant.tzinfo is None or instant.utcoffset() is None:
				raise ValueError("The clock datetime must carry a time zone.")
			return instant.timestamp()
		if type(instant) in (int, float) and math.isfinite(instant):
			return float(instant)
		raise ValueError("The clock must return a finite timestamp or an aware datetime.")

	def _evaluate_plan(
		self,
		app: str,
	) -> tuple[bool, bool, bool, bool, bool, bool, str | None, dict | None, frozenset[str]]:
		raw_settings = _settings().get(app)
		installed = app in frappe.get_installed_apps(_ensure_on_bench=True)
		managed = isinstance(raw_settings, dict) and installed
		snapshot = self._provider.snapshot(app) if managed else PlanSnapshot(None, False, False)
		settings = raw_settings if isinstance(raw_settings, dict) else {}
		enabled = managed and settings.get("enabled") is True
		plans = settings.get("plans") if isinstance(settings.get("plans"), dict) else {}
		plan = snapshot.plan
		subscribed = snapshot.subscribed
		suspended = snapshot.suspended
		raw_rules = plans.get(plan) if isinstance(plan, str) else None
		plan_rules = raw_rules if isinstance(raw_rules, dict) else None

		current_time = self._current_timestamp()
		if (
			managed
			and subscribed
			and "period_ends_at" in settings
			and current_time >= _periods(app, settings).end()
		):
			subscribed = False
		end = snapshot.access_ends_at
		if end is not None and not current_time < end:
			# CC-20: a cached paid snapshot cannot outlive the end of a stopped renewal.
			subscribed, suspended = False, True
		trial_ended = managed and _trial_ended(app, settings, snapshot.plan, current_time)

		free_plan = settings.get("free_plan")
		has_free_plan = (
			isinstance(free_plan, str) and bool(free_plan) and isinstance(plans.get(free_plan), dict)
		)
		on_paid_plan = subscribed and plan is not None and (not has_free_plan or plan != free_plan)
		grace_expired = bool(
			managed
			and on_paid_plan
			and self._grace_policy.has_expired(settings, plan_rules, snapshot, current_time)
		)

		if grace_expired:
			if has_free_plan:
				plan = free_plan
				plan_rules = plans[free_plan]
				active_features = _capabilities(plan_rules)
			elif plan_rules is not None and "paid_features" in plan_rules:
				raw_paid = plan_rules["paid_features"]
				if isinstance(raw_paid, (list, tuple)):
					paid_codes = _feature_codes(raw_paid)
					active_features = _capabilities(plan_rules) - paid_codes
				else:
					active_features = frozenset()
				plan = None
				subscribed = bool(active_features)
			else:
				active_features = frozenset()
				plan = None
				plan_rules = None
				subscribed = False
		else:
			active_features = _capabilities(plan_rules) if plan_rules else frozenset()

		return (
			installed,
			managed,
			enabled,
			subscribed,
			suspended,
			trial_ended,
			plan,
			plan_rules if isinstance(plan_rules, dict) else None,
			active_features,
		)

	def decide(self, app: str, feature: str, operation: str) -> dict:
		return self.decide_with_rules(app, feature, operation)[0]

	def decide_with_rules(self, app: str, feature: str, operation: str) -> tuple[dict, dict | None]:
		"""Return the decision and the plan rules that produced it (quota checks need the rules)."""
		(
			installed,
			managed,
			enabled,
			subscribed,
			suspended,
			trial_ended,
			plan,
			plan_rules,
			active_features,
		) = self._evaluate_plan(app)

		read_only = bool(managed and (trial_ended or (plan_rules and plan_rules.get("read_only"))))
		# A cached plan cannot grant access after suspension or a rejected subscription key.
		rolled_out = in_rollout(app, feature)
		entitled = bool(
			enabled
			and subscribed
			and isinstance(feature, str)
			and feature in active_features
			and rolled_out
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
				"rollout": rolled_out,
				"state": {
					"installed": installed,
					"subscribed": subscribed,
					"enabled": enabled,
					"suspended": suspended,
					"read_only": read_only,
				},
			},
			plan_rules,
		)

	def active_capabilities(self, app: str) -> frozenset[str]:
		"""Return the active, rolled-out capability codes granted to `app` on the current site."""
		(
			_installed,
			_managed,
			enabled,
			subscribed,
			_suspended,
			_trial_ended,
			_plan,
			_plan_rules,
			active_features,
		) = self._evaluate_plan(app)
		if not (enabled and subscribed):
			return frozenset()
		return frozenset(code for code in active_features if in_rollout(app, code))

	def workspace_visible(self, app: str, workspace: str | None = None) -> bool:
		"""Decide on the server whether `app`'s workspace is visible from its plan capabilities."""
		if not isinstance(app, str) or not app:
			return False
		if app in _CORE_MODULE_APPS:
			return True
		configured = _settings()
		if app not in configured:
			return True
		raw_settings = configured.get(app)
		if not isinstance(raw_settings, dict):
			return False
		capabilities = self.active_capabilities(app)
		if not capabilities:
			return False
		if workspace is not None and "workspaces" in raw_settings:
			workspace_rules = raw_settings.get("workspaces")
			if not isinstance(workspace_rules, Mapping):
				return False
			if workspace in workspace_rules:
				required_code = workspace_rules.get(workspace)
				return (
					isinstance(required_code, str)
					and bool(required_code)
					and required_code in capabilities
				)
		if "workspace_feature" in raw_settings:
			required_code = raw_settings.get("workspace_feature")
			return (
				isinstance(required_code, str)
				and bool(required_code)
				and required_code in capabilities
			)
		return True

	def module_open(self, app: str, action: str | None = None) -> bool:
		"""Decide server-side module endpoint entitlement from plan capabilities, independent of UI visibility."""
		if not isinstance(app, str) or not app:
			return False
		if app in _CORE_MODULE_APPS:
			return True
		configured = _settings()
		if app not in configured:
			return True
		raw_settings = configured.get(app)
		if not isinstance(raw_settings, dict):
			return False
		capabilities = self.active_capabilities(app)
		if not capabilities:
			return False
		if action is not None and "actions" in raw_settings:
			action_rules = raw_settings.get("actions")
			if not isinstance(action_rules, Mapping):
				return False
			if action in action_rules:
				required_code = action_rules.get(action)
				return (
					isinstance(required_code, str)
					and bool(required_code)
					and required_code in capabilities
				)
		return True

	def has_feature(self, app: str, feature: str, *, operation: str = "write") -> bool:
		return self.decide(app, feature, operation)["allowed"]

	def plan_state(self, app: str) -> dict:
		decision = self.decide(app, "", "read")
		return {"plan": decision["plan"], "state": decision["state"]}


def subscription_gate() -> SubscriptionGate:
	"""Build the production subscription gate with the external provider and server clock."""
	return SubscriptionGate(PressSubscriptionProvider(), SubscriptionGateClock())


def _base_decision(app: str, feature: str, operation: str) -> tuple[dict, dict | None]:
	return subscription_gate().decide_with_rules(app, feature, operation)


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
			and callable(getattr(store, "reserve_count", None))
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
		updated = None if limit == 0 else self._store.reserve_count(key, units, limit)
		if updated is None:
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
	"""Build the production quota usage service with the system clock and durable site counters."""
	return QuotaUsageService(SystemClock(), DatabaseUsageStore(quota_counter.site_counter()))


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


def _enforce_audit_immutability(doc, method=None) -> None:
	try:
		from platform_core.audit_history import enforce_append_only_audit
	except ModuleNotFoundError:
		import importlib.util
		from pathlib import Path

		audit_spec = importlib.util.spec_from_file_location(
			"platform_core_audit_history", Path(__file__).with_name("audit_history.py")
		)
		audit_module = importlib.util.module_from_spec(audit_spec)
		audit_spec.loader.exec_module(audit_module)
		enforce_append_only_audit = audit_module.enforce_append_only_audit
	enforce_append_only_audit(doc, method, runtime=frappe)


def rollout(app: str, feature: str, *, fallback):
	"""Run the new handler only for companies the feature is open for, else the old one.

	The new handler also needs the ordinary feature gate, so a company outside the plan keeps
	the old behaviour too.
	"""

	def decorate(function):
		@wraps(function)
		def staged(*args, **kwargs):
			if has_feature(app, feature, operation="read"):
				return function(*args, **kwargs)
			return fallback(*args, **kwargs)

		return staged

	return decorate


def guard_document(doc, method=None, *args, **kwargs) -> None:
	"""Refuse a record write while the record type's application is not writable.

	`platform_subscriptions.<app>.doctypes` maps a record type to its feature. Deletion is not
	gated: retention jobs and personal data erasure must work in a read-only application.
	"""
	# CC-204: audit history records are append-only on every write, cancel and rename event.
	_enforce_audit_immutability(doc, method)
	if any(getattr(frappe.flags, flag, False) for flag in _MAINTENANCE_FLAGS):
		return
	for app, settings in _settings().items():
		if not isinstance(settings, dict):
			continue
		doctypes = settings.get("doctypes")
		feature = doctypes.get(doc.doctype) if isinstance(doctypes, dict) else None
		if not feature:
			continue
		base, plan_rules = _base_decision(app, feature, "write")
		if not base["allowed"]:
			raise frappe.PermissionError(
				frappe._("This application is read-only. Upgrade the plan to change records.")
			)
		if _plan_quota_limit(plan_rules, feature)[0]:
			quota_service().consume(app, feature)


def require_export(doctype: str) -> None:
	"""Refuse a list export when the plan lacks the export capability of the record type (CC-166).

	`platform_subscriptions.<app>.exports` maps a record type to its capability code. A record type
	without such a rule is not gated here. Record rules stay with the export itself (G-70).
	An export is a read, so a read-only plan that holds the capability may still export.
	"""
	for app, settings in _settings().items():
		exports = settings.get("exports") if isinstance(settings, dict) else None
		capability = exports.get(doctype) if isinstance(exports, dict) else None
		if capability is None:
			continue
		if not isinstance(capability, str) or not has_feature(app, capability, operation="read"):
			raise frappe.PermissionError(frappe._("Your plan does not include this export."))


# Only the current site's plan and application flags are exposed.
@frappe.whitelist(methods=["GET"])
def feature_decision(app: str, feature: str, operation: str = "write") -> dict:
	"""Return the same application decision used by server-side feature guards."""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to check feature access."))
	app_settings = _settings().get(app)
	doctype = app_settings.get("permission_doctype") if isinstance(app_settings, dict) else None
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


class QuotaExceededError(Exception):
	"""Raised when a site has reached its effective plan or contract limit."""

	http_status_code = 429
	code = "quota_exceeded"


def normalize_site_identifier(raw_site: object) -> str:
	"""Return a lowercase site host identifier without port."""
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


def _resolve_zone(timezone_name: str) -> ZoneInfo:
	try:
		return ZoneInfo(timezone_name or DEFAULT_TIMEZONE)
	except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
		raise ValueError(f"Unknown timezone: {timezone_name!r}") from exc


def _parse_calendar_day(raw_value: object) -> date | None:
	if type(raw_value) is date:
		return raw_value
	if isinstance(raw_value, str) and _CALENDAR_DAY_PATTERN.fullmatch(raw_value):
		return date.fromisoformat(raw_value)
	return None


def _parse_bound_instant(raw_value: object, zone: ZoneInfo) -> datetime:
	if type(raw_value) is date:
		raise ValueError("Expected a datetime instant, not a calendar date.")
	if isinstance(raw_value, datetime):
		parsed = raw_value
	elif isinstance(raw_value, str) and raw_value.strip() and not _CALENDAR_DAY_PATTERN.fullmatch(raw_value):
		normalized_text = raw_value.strip()
		if normalized_text.endswith("Z"):
			normalized_text = normalized_text[:-1] + "+00:00"
		parsed = datetime.fromisoformat(normalized_text)
	else:
		raise ValueError(f"Invalid date boundary: {raw_value!r}")
	if parsed.tzinfo is None or parsed.utcoffset() is None:
		parsed = parsed.replace(tzinfo=zone)
	return parsed.astimezone(timezone.utc)


def _validated_int_limits(raw_limits: object) -> dict[str, int]:
	if not isinstance(raw_limits, Mapping):
		raise ValueError("Limits must be a mapping.")
	checked: dict[str, int] = {}
	for metric_name, metric_limit in raw_limits.items():
		if not isinstance(metric_name, str) or not metric_name.strip():
			raise ValueError("Limit metric name must be non-empty text.")
		if type(metric_limit) is not int or metric_limit < 0:
			raise ValueError(f"Limit for {metric_name!r} must be a non-negative integer.")
		checked[metric_name.strip()] = metric_limit
	return checked


@dataclass(frozen=True, slots=True)
class ContractDateRange:
	"""Inclusive contract validity window defined as calendar days or UTC instants."""

	start_day: date | None = None
	end_day: date | None = None
	start_instant: datetime | None = None
	end_instant: datetime | None = None

	def __post_init__(self) -> None:
		has_days = self.start_day is not None or self.end_day is not None
		has_instants = self.start_instant is not None or self.end_instant is not None
		if has_days == has_instants:
			raise ValueError("ContractDateRange requires either calendar day bounds or instant bounds.")
		if has_days:
			if type(self.start_day) is not date or type(self.end_day) is not date:
				raise ValueError("Calendar day bounds must be datetime.date values.")
			if self.start_day > self.end_day:
				raise ValueError("Contract start date cannot follow end date.")
		else:
			if (
				not isinstance(self.start_instant, datetime)
				or not isinstance(self.end_instant, datetime)
				or self.start_instant.utcoffset() is None
				or self.end_instant.utcoffset() is None
			):
				raise ValueError("Instant bounds must be timezone-aware datetimes.")
			if self.start_instant > self.end_instant:
				raise ValueError("Contract start instant cannot follow end instant.")

	@classmethod
	def parse(
		cls,
		start_raw: object,
		end_raw: object,
		*,
		timezone_name: str = DEFAULT_TIMEZONE,
	):
		if start_raw is None or end_raw is None:
			raise ValueError("Contract date range requires both start and end boundaries.")
		zone = _resolve_zone(timezone_name)
		first_day = _parse_calendar_day(start_raw)
		last_day = _parse_calendar_day(end_raw)
		if first_day is not None or last_day is not None:
			if first_day is None or last_day is None:
				raise ValueError("Contract date range cannot mix calendar days and timestamps.")
			return cls(start_day=first_day, end_day=last_day)
		return cls(
			start_instant=_parse_bound_instant(start_raw, zone),
			end_instant=_parse_bound_instant(end_raw, zone),
		)

	def contains(self, instant: datetime, *, timezone_name: str = DEFAULT_TIMEZONE) -> bool:
		if not isinstance(instant, datetime) or instant.utcoffset() is None:
			raise ValueError("Clock must supply a timezone-aware datetime.")
		if self.start_day is not None and self.end_day is not None:
			local_day = instant.astimezone(_resolve_zone(timezone_name)).date()
			return self.start_day <= local_day <= self.end_day
		if self.start_instant is None or self.end_instant is None:
			raise ValueError("Contract instant bounds are missing.")
		utc_instant = instant.astimezone(timezone.utc)
		return self.start_instant <= utc_instant <= self.end_instant


@dataclass(frozen=True, slots=True)
class ContractLimitException:
	"""Date-bounded contract limit override scoped to one institution."""

	app: str
	date_range: ContractDateRange
	site: str = ""
	organization: str = ""
	plan: str | None = None
	limits: Mapping[str, int] = field(default_factory=dict)
	quotas: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
	multiplier: int | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.app, str) or not self.app.strip():
			raise ValueError("Contract exception requires an application name.")
		if not isinstance(self.date_range, ContractDateRange):
			raise ValueError("Contract exception requires a ContractDateRange.")
		normalized_site = normalize_site_identifier(self.site)
		cleaned_org = self.organization.strip() if isinstance(self.organization, str) else ""
		if not normalized_site and not cleaned_org:
			raise ValueError("Contract exception must target a specific site or organization.")
		cleaned_plan = None
		if self.plan is not None:
			if not isinstance(self.plan, str) or not self.plan.strip():
				raise ValueError("Contract exception plan must be non-empty text when provided.")
			cleaned_plan = self.plan.strip()
		if self.multiplier is not None and (type(self.multiplier) is not int or self.multiplier < 1):
			raise ValueError("Contract exception multiplier must be a positive integer.")

		checked_limits = _validated_int_limits(self.limits)
		if not isinstance(self.quotas, Mapping):
			raise ValueError("Contract exception quotas must be a mapping.")
		checked_quotas: dict[str, Mapping[str, int]] = {}
		for quota_name, quota_fields in self.quotas.items():
			if not isinstance(quota_name, str) or not quota_name.strip():
				raise ValueError("Quota group name must be non-empty text.")
			checked_quotas[quota_name.strip()] = MappingProxyType(_validated_int_limits(quota_fields))

		if not checked_limits and not checked_quotas and self.multiplier is None:
			raise ValueError("Contract exception must define limits, quotas or a multiplier.")

		object.__setattr__(self, "app", self.app.strip())
		object.__setattr__(self, "site", normalized_site)
		object.__setattr__(self, "organization", cleaned_org)
		object.__setattr__(self, "plan", cleaned_plan)
		object.__setattr__(self, "limits", MappingProxyType(checked_limits))
		object.__setattr__(self, "quotas", MappingProxyType(checked_quotas))

	@classmethod
	def from_mapping(
		cls,
		app: str,
		raw_entry: Mapping[str, object],
		*,
		timezone_name: str = DEFAULT_TIMEZONE,
	):
		if not isinstance(raw_entry, Mapping):
			raise ValueError("Contract exception entry must be a mapping.")
		start_bound = next((raw_entry.get(key) for key in _START_KEYS if key in raw_entry), None)
		end_bound = next((raw_entry.get(key) for key in _END_KEYS if key in raw_entry), None)
		parsed_range = ContractDateRange.parse(start_bound, end_bound, timezone_name=timezone_name)

		raw_quotas: dict[str, object] = {}
		nested_quotas = raw_entry.get("quotas")
		if nested_quotas is not None:
			if not isinstance(nested_quotas, Mapping):
				raise ValueError("quotas must be a mapping.")
			raw_quotas.update(nested_quotas)
		if "ai_quota" in raw_entry and "ai_quota" not in raw_quotas:
			raw_quotas["ai_quota"] = raw_entry["ai_quota"]

		raw_limits = raw_entry.get("limits")
		return cls(
			app=app,
			date_range=parsed_range,
			site=str(raw_entry.get("site") or "") if isinstance(raw_entry.get("site", ""), str) else "",
			organization=(
				str(raw_entry.get("organization") or "")
				if isinstance(raw_entry.get("organization", ""), str)
				else ""
			),
			plan=raw_entry.get("plan"),  # type: ignore[arg-type]
			limits={} if raw_limits is None else raw_limits,  # type: ignore[arg-type]
			quotas=raw_quotas,  # type: ignore[arg-type]
			multiplier=raw_entry.get("multiplier"),  # type: ignore[arg-type]
		)

	def applies_to(
		self,
		*,
		site: str,
		organization: str,
		app: str,
		plan: str | None,
		instant: datetime,
		timezone_name: str = DEFAULT_TIMEZONE,
	) -> bool:
		if app != self.app:
			return False
		if self.plan is not None and plan != self.plan:
			return False
		active_site = normalize_site_identifier(site)
		active_org = organization.strip() if isinstance(organization, str) else ""
		if self.site and active_site != self.site:
			return False
		if self.organization and active_org != self.organization:
			return False
		return self.date_range.contains(instant, timezone_name=timezone_name)

	def apply_to_limits(self, base_limits: Mapping[str, int]) -> dict[str, int]:
		checked_base = _validated_int_limits(base_limits)
		factor = self.multiplier if self.multiplier is not None else 1
		effective = {metric: bound * factor for metric, bound in checked_base.items()}
		effective.update(self.limits)
		return effective

	def apply_to_quota(self, quota_name: str, base_quota: Mapping[str, int]) -> dict[str, int]:
		checked_base = _validated_int_limits(base_quota)
		factor = self.multiplier if self.multiplier is not None else 1
		effective = {metric: bound * factor for metric, bound in checked_base.items()}
		override_fields = self.quotas.get(quota_name)
		if override_fields:
			effective.update(override_fields)
		return effective


class SubscriptionClock(Protocol):
	"""Clock port supplying the current timezone-aware instant."""

	def now(self) -> datetime:
		"""Return the current timezone-aware datetime."""


class SubscriptionRuntime(Protocol):
	"""Runtime port providing active company site, session, permissions and plan state."""

	def active_site(self) -> str:
		"""Return the active tenant site identifier."""

	def active_organization(self) -> str:
		"""Return the organization identifier bound to the active site, if configured."""

	def site_timezone(self) -> str:
		"""Return the IANA timezone configured for the active site."""

	def current_user(self) -> str:
		"""Return the authenticated session user, or 'Guest'."""

	def has_record_permission(
		self,
		doctype: str,
		*,
		permission_type: str = "read",
		record: object = None,
	) -> bool:
		"""Return True when the current user holds `permission_type` access on `doctype`."""

	def app_settings(self, app: str) -> Mapping[str, object] | None:
		"""Return the subscription configuration dictionary for `app`."""

	def plan_snapshot(self, app: str) -> Mapping[str, object]:
		"""Return `{'plan': ..., 'state': ...}` for `app` on the active site."""

	def deny_permission(self, message: str) -> None:
		"""Raise the framework permission error with a translated message."""


class ContractExceptionSource(Protocol):
	"""Repository port reading contract-specific limit exceptions for an application."""

	def list_exceptions(self, app: str) -> Sequence[ContractLimitException]:
		"""Return parsed contract exceptions configured for `app`."""


class QuotaUsageStore(Protocol):
	"""Site-isolated counter store enforcing numeric subscription quotas."""

	def reserve(self, *, site: str, app: str, metric: str, limit: int, amount: int = 1) -> int:
		"""Reserve `amount` units under `(site, app, metric)` or raise QuotaExceededError."""

	def used(self, *, site: str, app: str, metric: str) -> int:
		"""Return the reserved unit count for `(site, app, metric)`."""


class SystemSubscriptionClock:
	"""Production clock aligned with the module time source in UTC."""

	def now(self) -> datetime:
		return datetime.fromtimestamp(time(), tz=timezone.utc)


class InMemoryQuotaUsageStore:
	"""Site-isolated in-memory QuotaUsageStore for service and sandbox tests."""

	def __init__(self) -> None:
		self._counters: dict[tuple[str, str, str], int] = {}

	def reserve(self, *, site: str, app: str, metric: str, limit: int, amount: int = 1) -> int:
		normalized_site = normalize_site_identifier(site)
		counter_key = (normalized_site, app, metric)
		current = self._counters.get(counter_key, 0)
		if current + amount > limit:
			raise QuotaExceededError("Plan quota exceeded for this action.")
		updated = current + amount
		self._counters[counter_key] = updated
		return updated

	def used(self, *, site: str, app: str, metric: str) -> int:
		normalized_site = normalize_site_identifier(site)
		return self._counters.get((normalized_site, app, metric), 0)


class FrappeQuotaUsageStore:
	"""Site-scoped quota counter kept in the site database (CC-P179).

	The check and the reservation are one step under a row lock. The site cache only speeds up
	`used` and is rebuilt from the row after a restart.
	"""

	def __init__(self, counter=None) -> None:
		if counter is None:
			counter = quota_counter.site_counter()
		self._counter = counter

	def _key(self, site: str, app: str, metric: str) -> str:
		return f"{_CACHE_PREFIX}:quota:{normalize_site_identifier(site)}:{app}:{metric}"

	def reserve(self, *, site: str, app: str, metric: str, limit: int, amount: int = 1) -> int:
		updated = self._counter.reserve(self._key(site, app, metric), amount, limit)
		if updated is None:
			raise QuotaExceededError(frappe._("Plan quota exceeded for this action."))
		return updated

	def used(self, *, site: str, app: str, metric: str) -> int:
		return self._counter.used(self._key(site, app, metric))


class FrappeSubscriptionRuntime:
	"""Adapts Frappe's site, session, permission and plan configuration to SubscriptionRuntime."""

	def active_site(self) -> str:
		local_ctx = getattr(frappe, "local", None)
		return normalize_site_identifier(getattr(local_ctx, "site", None))

	def active_organization(self) -> str:
		if getattr(frappe, "conf", None) is None:
			return ""
		raw_org = frappe.conf.get("keycloak_organization_id")
		if isinstance(raw_org, str) and raw_org.strip() and raw_org.strip() != "None":
			return raw_org.strip()
		return ""

	def site_timezone(self) -> str:
		utils_mod = getattr(frappe, "utils", None)
		getter = getattr(utils_mod, "get_system_timezone", None)
		if callable(getter):
			configured_tz = getter()
			if isinstance(configured_tz, str) and configured_tz.strip():
				return configured_tz.strip()
		return DEFAULT_TIMEZONE

	def current_user(self) -> str:
		session = getattr(frappe, "session", None)
		raw_user = getattr(session, "user", None)
		return raw_user if isinstance(raw_user, str) else ""

	def has_record_permission(
		self,
		doctype: str,
		*,
		permission_type: str = "read",
		record: object = None,
	) -> bool:
		if record is None:
			return bool(frappe.has_permission(doctype, ptype=permission_type, print_logs=False))
		return bool(frappe.has_permission(doctype, ptype=permission_type, doc=record, print_logs=False))

	def app_settings(self, app: str) -> Mapping[str, object] | None:
		raw_settings = _settings()
		if not isinstance(raw_settings, Mapping):
			return None
		app_entry = raw_settings.get(app)
		return app_entry if isinstance(app_entry, Mapping) else None

	def plan_snapshot(self, app: str) -> Mapping[str, object]:
		return plan_state(app)

	def deny_permission(self, message: str) -> None:
		raise frappe.PermissionError(frappe._(message))


class FrappeContractExceptionSource:
	"""Reads date-bounded institution contract exceptions from subscription configuration."""

	def __init__(self, runtime: SubscriptionRuntime | None = None) -> None:
		self._runtime = runtime or FrappeSubscriptionRuntime()

	def list_exceptions(self, app: str) -> Sequence[ContractLimitException]:
		timezone_name = self._runtime.site_timezone()
		raw_entries: list[Mapping[str, object]] = []

		app_config = self._runtime.app_settings(app)
		if isinstance(app_config, Mapping):
			inline_entries = app_config.get("contract_exceptions")
			if isinstance(inline_entries, Sequence) and not isinstance(inline_entries, (str, bytes)):
				for candidate in inline_entries:
					if isinstance(candidate, Mapping):
						raw_entries.append(candidate)

		parsed_exceptions: list[ContractLimitException] = []
		for candidate in raw_entries:
			try:
				parsed_exceptions.append(
					ContractLimitException.from_mapping(app, candidate, timezone_name=timezone_name)
				)
			except ValueError:
				continue
		return tuple(parsed_exceptions)


def _require_dependency(dependency: object, label: str, required_methods: Sequence[str]) -> None:
	if dependency is None or not all(
		callable(getattr(dependency, method, None)) for method in required_methods
	):
		raise TypeError(f"ContractLimitService requires a valid {label} dependency.")


class ContractLimitService:
	"""Resolves and enforces institution contract-specific limits without mutating general plans."""

	def __init__(
		self,
		runtime: SubscriptionRuntime,
		exception_source: ContractExceptionSource,
		clock: SubscriptionClock,
		usage_store: QuotaUsageStore,
	) -> None:
		_require_dependency(
			runtime,
			"runtime",
			(
				"active_site",
				"active_organization",
				"site_timezone",
				"current_user",
				"has_record_permission",
				"app_settings",
				"plan_snapshot",
				"deny_permission",
			),
		)
		_require_dependency(exception_source, "exception_source", ("list_exceptions",))
		_require_dependency(clock, "clock", ("now",))
		_require_dependency(usage_store, "usage_store", ("reserve", "used"))
		self._runtime = runtime
		self._exception_source = exception_source
		self._clock = clock
		self._usage_store = usage_store

	def _active_plan_rules(self, app: str) -> tuple[str, Mapping[str, object]] | None:
		snapshot = self._runtime.plan_snapshot(app)
		plan = snapshot.get("plan")
		state = snapshot.get("state")
		if not isinstance(plan, str) or not plan or not isinstance(state, Mapping):
			return None
		if not (state.get("installed") and state.get("subscribed") and state.get("enabled")):
			return None
		if state.get("suspended") or state.get("read_only"):
			return None
		app_config = self._runtime.app_settings(app)
		plans = app_config.get("plans") if isinstance(app_config, Mapping) else None
		plan_rules = plans.get(plan) if isinstance(plans, Mapping) else None
		if not isinstance(plan_rules, Mapping):
			return None
		return plan, plan_rules

	def active_exception(self, app: str, *, plan: str | None = None) -> ContractLimitException | None:
		current_instant = self._clock.now()
		if not isinstance(current_instant, datetime) or current_instant.utcoffset() is None:
			raise ValueError("SubscriptionClock.now() must return a timezone-aware datetime.")
		active_site = normalize_site_identifier(self._runtime.active_site())
		active_org = self._runtime.active_organization()
		if not active_site and not active_org:
			return None
		timezone_name = self._runtime.site_timezone() or DEFAULT_TIMEZONE
		matched_generic: ContractLimitException | None = None
		matched_plan: ContractLimitException | None = None
		for candidate in self._exception_source.list_exceptions(app):
			if candidate.applies_to(
				site=active_site,
				organization=active_org,
				app=app,
				plan=plan,
				instant=current_instant,
				timezone_name=timezone_name,
			):
				if candidate.plan is not None:
					matched_plan = candidate
				else:
					matched_generic = candidate
		return matched_plan if matched_plan is not None else matched_generic

	def effective_limits(self, app: str) -> dict[str, int] | None:
		resolved = self._active_plan_rules(app)
		if resolved is None:
			return None
		plan_name, plan_rules = resolved
		try:
			base_limits = _validated_int_limits(plan_rules.get("limits", {}))
		except ValueError:
			return None
		contract_exception = self.active_exception(app, plan=plan_name)
		if contract_exception is None:
			return dict(base_limits)
		return contract_exception.apply_to_limits(base_limits)

	def effective_quota(self, app: str, quota_name: str) -> dict[str, int] | None:
		resolved = self._active_plan_rules(app)
		if resolved is None:
			return None
		plan_name, plan_rules = resolved
		raw_quota = plan_rules.get(quota_name)
		try:
			base_quota = _validated_int_limits(raw_quota)
		except ValueError:
			return None
		contract_exception = self.active_exception(app, plan=plan_name)
		if contract_exception is None:
			return dict(base_quota)
		return contract_exception.apply_to_quota(quota_name, base_quota)

	def authorize_and_consume(
		self,
		app: str,
		metric: str,
		*,
		amount: int = 1,
		permission_type: str = "write",
		doctype: str | None = None,
		record: object = None,
	) -> dict[str, object]:
		if type(amount) is not int or amount < 1:
			raise ValueError("Quota consumption amount must be a positive integer.")
		active_site = normalize_site_identifier(self._runtime.active_site())
		if not active_site:
			self._runtime.deny_permission("This feature is unavailable for this action.")
		session_user = self._runtime.current_user()
		if session_user in ("", "Guest"):
			self._runtime.deny_permission("Log in to check feature access.")
		app_config = self._runtime.app_settings(app)
		configured_doctype = app_config.get("permission_doctype") if isinstance(app_config, Mapping) else None
		target_doctype = doctype or (configured_doctype if isinstance(configured_doctype, str) else "")
		if not target_doctype:
			self._runtime.deny_permission("Feature status is unavailable for this app.")
		if not self._runtime.has_record_permission(
			target_doctype,
			permission_type=permission_type,
			record=record,
		):
			self._runtime.deny_permission("You cannot read this app's records.")
		limits = self.effective_limits(app)
		if limits is None or metric not in limits:
			self._runtime.deny_permission("This feature is unavailable for this action.")
		metric_limit = limits[metric]
		used_count = self._usage_store.reserve(
			site=active_site,
			app=app,
			metric=metric,
			limit=metric_limit,
			amount=amount,
		)
		return {
			"site": active_site,
			"app": app,
			"metric": metric,
			"limit": metric_limit,
			"used": used_count,
			"remaining": max(0, metric_limit - used_count),
		}


def contract_limit_service() -> ContractLimitService:
	"""Construct a ContractLimitService wired to Frappe's runtime, config, clock and cache."""
	runtime = FrappeSubscriptionRuntime()
	return ContractLimitService(
		runtime=runtime,
		exception_source=FrappeContractExceptionSource(runtime),
		clock=SystemSubscriptionClock(),
		usage_store=FrappeQuotaUsageStore(),
	)


def effective_limits(app: str) -> dict[str, int] | None:
	"""Return effective scalar plan limits for `app` on the active site."""
	return contract_limit_service().effective_limits(app)


def effective_quota(app: str, quota_name: str) -> dict[str, int] | None:
	"""Return effective structured plan quota `quota_name` for `app` on the active site."""
	return contract_limit_service().effective_quota(app, quota_name)


def consume_quota(
	app: str,
	metric: str,
	*,
	amount: int = 1,
	permission_type: str = "write",
	doctype: str | None = None,
	record: object = None,
) -> dict[str, object]:
	"""Check site, user and record permissions and reserve `amount` from `metric`."""
	return contract_limit_service().authorize_and_consume(
		app,
		metric,
		amount=amount,
		permission_type=permission_type,
		doctype=doctype,
		record=record,
	)


def require_quota(
	app: str,
	metric: str,
	*,
	amount: int = 1,
	permission_type: str = "write",
	doctype: str | None = None,
):
	"""Enforce server-side permissions and effective contract-aware quota before an action runs."""

	def decorate(function):
		@wraps(function)
		def guarded(*args, **kwargs):
			consume_quota(
				app,
				metric,
				amount=amount,
				permission_type=permission_type,
				doctype=doctype,
			)
			return function(*args, **kwargs)

		return guarded

	return decorate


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


def membership_limit() -> int | None:
	"""The site selects its membership plan with platform_membership_app.

	Unmanaged sites keep their existing behavior. Managed sites require a writable
	plan with a non-negative integer member_limit, including during a trial.
	"""
	app = frappe.conf.get("platform_membership_app")
	if app is None or app == "":
		return None
	if isinstance(app, str) and app:
		current = plan_state(app)
		state = current["state"]
		plan = _settings().get(app, {}).get("plans", {}).get(current["plan"]) or {}
		limit = plan.get("member_limit")
		if (
			state["enabled"]
			and state["subscribed"]
			and not state["suspended"]
			and not state["read_only"]
			and type(limit) is int
			and limit >= 0
		):
			return limit
	frappe.throw(
		frappe._(
			"No active plan with a valid membership limit is available.", context="platform_core.identity"
		),
		frappe.ValidationError,
	)


# CC-39: roles that may choose the company's plan. Both belong to the site of this company only.
PLAN_ADMIN_ROLES = frozenset({"System Manager", "Tenant Admin"})


def _active_member_count() -> int | None:
	"""Active memberships of this site's company, or None without a company setting.

	Another company's memberships never count.
	"""
	from platform_core.identity import site_membership

	organization = site_membership.site_organization()
	if not organization:
		return None
	return frappe.db.count(
		site_membership.MEMBERSHIP_DOCTYPE,
		{"organization": organization, "status": site_membership.ACTIVE},
	)


def member_limit_check(app: str, plan: str) -> dict:
	"""Compare the target plan's member limit with the company's active members (CC-39).

	`platform_subscriptions.<app>.plans.<plan>.max_members` holds the limit. A plan without it has no
	limit. The check only reads: it never ends a membership. Trusted server code only.
	"""
	plans = (_settings().get(app) or {}).get("plans") or {}
	rules = plans.get(plan) if isinstance(plan, str) else None
	if not isinstance(rules, dict):
		frappe.throw(frappe._("This plan is not available for this app."), frappe.ValidationError)
	limit = rules.get("max_members")
	if limit is not None and (type(limit) is not int or limit < 0):
		# A broken limit must not let a move through.
		frappe.throw(frappe._("This plan's member limit is not valid."), frappe.ValidationError)
	active = _active_member_count()
	if active is None:
		if limit is not None:
			# Without the company setting the members cannot be counted, so a limit cannot be met.
			frappe.throw(
				frappe._("The site has no company setting. Members cannot be counted."),
				frappe.ValidationError,
			)
		active = 0
	to_remove = max(0, active - limit) if limit is not None else 0
	return {
		"accepted": to_remove == 0,
		"plan": plan,
		"member_limit": limit,
		"active_members": active,
		"members_to_remove": to_remove,
	}


@frappe.whitelist(methods=["POST"])
def select_plan(app: str, plan: str) -> dict:
	"""Accept the company's move to `plan` only when its active members fit the plan (CC-39).

	Over the limit the call is refused and names how many memberships to end first. Nobody is removed
	automatically. The price difference is not part of this check.
	"""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to change the plan."))
	if not PLAN_ADMIN_ROLES.intersection(frappe.get_roles(frappe.session.user)):
		raise frappe.PermissionError(frappe._("Only the company administrator can change the plan."))
	check = member_limit_check(app, plan)
	if not check["accepted"]:
		frappe.throw(
			frappe._(
				"This plan allows {0} members and the company has {1} active members. "
				"End {2} membership(s) before choosing this plan."
			).format(check["member_limit"], check["active_members"], check["members_to_remove"]),
			frappe.ValidationError,
		)
	return check


class PaymentNoticeRejected(frappe.PermissionError):
	"""Press did not confirm the payment notice. Nothing changes."""

	http_status_code = 401


@dataclass(frozen=True)
class SubscriptionEvent:
	"""One payment notice that Press confirmed for an app this site manages."""

	app: str
	plan: str | None
	enabled: bool


def _fetch_plan(app: str) -> tuple[str | None, bool, bool] | None:
	"""Ask Press for the app's current plan, past the cache: `(plan, subscribed, suspended)` (CC-170)."""
	snapshot = PressSubscriptionProvider()._fetch(app)
	if snapshot is None:
		return None
	return snapshot.plan, snapshot.subscribed, snapshot.suspended


class PressNoticeVerifier:
	"""Check a payment notice with Press, the provider, before anything trusts it (CC-170).

	A notice body proves nothing by itself. Press is asked through its own subscription method,
	with the app key Press placed in this site's configuration. The notice is verified only when
	Press reports the same plan and the same enabled state. Any other answer, or no answer, rejects it.
	"""

	def __init__(self, fetch_plan=None):
		self._fetch_plan = fetch_plan or _fetch_plan

	def verify(self, app, plan, enabled) -> SubscriptionEvent:
		if not isinstance(app, str) or app not in _settings():
			raise PaymentNoticeRejected(frappe._("This payment notice is not valid."))
		if app not in frappe.get_installed_apps(_ensure_on_bench=True):
			raise PaymentNoticeRejected(frappe._("This payment notice is not valid."))
		if (plan is not None and (not isinstance(plan, str) or not plan)) or enabled not in (0, 1):
			raise PaymentNoticeRejected(frappe._("This payment notice is not valid."))
		confirmed = self._fetch_plan(app)
		# Press answers a rejected key with no plan and a suspended state.
		if confirmed is None or (confirmed[0], confirmed[1]) != (plan, bool(enabled)):
			raise PaymentNoticeRejected(frappe._("The provider did not confirm this payment notice."))
		return SubscriptionEvent(app=app, plan=plan, enabled=bool(enabled))


class PaymentNoticeInbox:
	"""Pass each verified payment notice to the subscription as exactly one event."""

	def __init__(self, verifier: PressNoticeVerifier, apply_event):
		self._verifier = verifier
		self._apply_event = apply_event

	def receive(self, app, plan, enabled) -> SubscriptionEvent:
		event = self._verifier.verify(app, plan, enabled)
		self._apply_event(event)
		return event


def apply_subscription_event(event: SubscriptionEvent) -> None:
	"""Drop the cached plan snapshot and synchronize module workspace visibility."""
	subscription_update_hook()


# Press calls this without a session. Only a notice that Press itself confirms changes anything.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=NOTICE_RATE_LIMIT, seconds=60)
def payment_notice(app=None, plan=None, enabled=None) -> dict:
	"""Receive one payment notice for an app of this site and check its source with Press."""
	inbox = PaymentNoticeInbox(PressNoticeVerifier(), apply_subscription_event)
	inbox.receive(app, plan, enabled)
	return {"accepted": True}


@dataclass(frozen=True, slots=True)
class WorkspaceRecord:
	"""One shared workspace belonging to an installed module on the active site."""

	name: str
	module: str
	app: str
	standard: bool
	visible: bool


class WorkspaceVisibilityStore(Protocol):
	"""Persistence port reading and updating module workspace visibility on the current site."""

	def list_workspaces(self, app: str) -> Sequence[WorkspaceRecord]: ...

	def set_visibility(self, workspace: WorkspaceRecord, *, visible: bool) -> bool: ...

	def invalidate_navigation(self) -> None: ...


def _to_flag(raw_flag: object) -> bool:
	if isinstance(raw_flag, bool):
		return raw_flag
	if isinstance(raw_flag, (int, float)):
		return bool(int(raw_flag))
	if isinstance(raw_flag, str) and raw_flag.strip().isdigit():
		return bool(int(raw_flag.strip()))
	return bool(raw_flag)


class FrappeWorkspaceVisibilityStore:
	"""Reads and updates site-local module workspace visibility through Frappe's workspace layer."""

	def __init__(self, runtime: object = None) -> None:
		self._runtime = runtime

	def _active_runtime(self):
		return frappe if self._runtime is None else self._runtime

	@staticmethod
	def _custom_workspace_tools(active: object):
		if getattr(active, "__file__", None) is None:
			return None, None
		try:
			from frappe.desk.doctype.custom_workspace.custom_workspace import (
				get_customization,
				upsert_property_customization,
			)
		except ImportError:
			return None, None
		return get_customization, upsert_property_customization

	@staticmethod
	def _layer_visibility(active: object, workspace_name: str, get_customization) -> str | None:
		if callable(get_customization):
			customization = get_customization(workspace_name)
			if customization is not None:
				raw_vis = _read_row_field(customization, "visibility")
				return raw_vis if isinstance(raw_vis, str) else None
			return None
		database = getattr(active, "db", None)
		reader = getattr(database, "get_value", None)
		if callable(reader):
			stored_vis = reader("Custom Workspace", workspace_name, "visibility")
			return stored_vis if isinstance(stored_vis, str) else None
		return None

	def list_workspaces(self, app: str) -> Sequence[WorkspaceRecord]:
		if not isinstance(app, str) or not app or app in _CORE_MODULE_APPS:
			return ()
		active = self._active_runtime()
		query_all = getattr(active, "get_all", None)
		if not callable(query_all):
			return ()
		# list-limit: the module definitions of one installed application, fixed by its code.
		defined_modules = set(query_all("Module Def", filters={"app_name": app}, pluck="name") or ())
		if not defined_modules:
			return ()
		# list-limit: the shared workspaces of one installed application on this site.
		pages = query_all(
			"Workspace",
			filters={"public": 1, "module": ["in", sorted(defined_modules)]},
			fields=["name", "module", "is_hidden", "standard", "public"],
		)
		get_customization, _unused_upsert = self._custom_workspace_tools(active)
		records: list[WorkspaceRecord] = []
		for page in pages or ():
			page_name = _read_row_field(page, "name")
			module_name = _read_row_field(page, "module")
			if not isinstance(page_name, str) or not page_name or not isinstance(module_name, str):
				continue
			is_standard = _to_flag(_read_row_field(page, "standard"))
			base_hidden = _to_flag(_read_row_field(page, "is_hidden"))
			currently_visible = not base_hidden
			if is_standard:
				layer_vis = self._layer_visibility(active, page_name, get_customization)
				if layer_vis == "Hidden":
					currently_visible = False
				elif layer_vis == "Visible":
					currently_visible = True
			records.append(
				WorkspaceRecord(
					name=page_name,
					module=module_name,
					app=app,
					standard=is_standard,
					visible=currently_visible,
				)
			)
		return tuple(records)

	def set_visibility(self, workspace: WorkspaceRecord, *, visible: bool) -> bool:
		if workspace.visible == visible:
			return False
		active = self._active_runtime()
		target_visibility = "Visible" if visible else "Hidden"
		_unused_get, upsert_customization = self._custom_workspace_tools(active)
		if workspace.standard:
			if callable(upsert_customization):
				upsert_customization(workspace.name, visibility=target_visibility)
				return True
			database = getattr(active, "db", None)
			setter = getattr(database, "set_value", None)
			if callable(setter):
				setter("Custom Workspace", workspace.name, "visibility", target_visibility)
				return True
			return False
		database = getattr(active, "db", None)
		setter = getattr(database, "set_value", None)
		if not callable(setter):
			return False
		setter("Workspace", workspace.name, "is_hidden", 0 if visible else 1, update_modified=False)
		cache_service = getattr(active, "cache", None)
		delete_key = getattr(cache_service, "delete_key", None)
		if callable(delete_key):
			delete_key("bootinfo")
		return True

	def invalidate_navigation(self) -> None:
		active = self._active_runtime()
		cache_service = getattr(active, "cache", None)
		setter = getattr(cache_service, "set_value", None)
		if callable(setter):
			setter(_SHELL_PERMISSION_VERSION_KEY, uuid4().hex)
		local_ctx = getattr(active, "local", None)
		local_flags = getattr(local_ctx, "flags", None)
		if isinstance(local_flags, dict):
			local_flags.pop("platform_core_site_cache_changed", None)
		req_cache = getattr(local_ctx, "request_cache", None)
		if isinstance(req_cache, dict):
			req_cache.pop("get_workspaces", None)


class ModuleWorkspaceVisibilityService:
	"""Synchronize site-local module workspace visibility from plan capabilities (CC-P253)."""

	def __init__(
		self,
		gate: SubscriptionGate,
		store: WorkspaceVisibilityStore,
	) -> None:
		if gate is None or not callable(getattr(gate, "workspace_visible", None)):
			raise MissingServiceError(
				"ModuleWorkspaceVisibilityService needs a SubscriptionGate with workspace_visible()."
			)
		if store is None or not (
			callable(getattr(store, "list_workspaces", None))
			and callable(getattr(store, "set_visibility", None))
			and callable(getattr(store, "invalidate_navigation", None))
		):
			raise MissingServiceError(
				"ModuleWorkspaceVisibilityService needs a WorkspaceVisibilityStore."
			)
		self._gate = gate
		self._store = store

	def sync_app(self, app: str) -> dict[str, bool]:
		"""Apply plan-capability visibility to every shared workspace of `app` on this site."""
		if not isinstance(app, str) or app not in _settings():
			return {}
		workspaces = self._store.list_workspaces(app)
		if not workspaces:
			return {}
		decisions: dict[str, bool] = {}
		changed = False
		for workspace in workspaces:
			visible = bool(self._gate.workspace_visible(app, workspace.name))
			decisions[workspace.name] = visible
			if self._store.set_visibility(workspace, visible=visible):
				changed = True
		if changed:
			self._store.invalidate_navigation()
		return decisions

	def sync_all(self) -> dict[str, dict[str, bool]]:
		"""Synchronize workspace visibility for every subscription-managed app on this site."""
		outcomes: dict[str, dict[str, bool]] = {}
		for app in tuple(_settings()):
			app_decisions = self.sync_app(app)
			if app_decisions:
				outcomes[app] = app_decisions
		return outcomes


def workspace_visibility_service() -> ModuleWorkspaceVisibilityService:
	"""Build the production workspace visibility service with the subscription gate and site store."""
	return ModuleWorkspaceVisibilityService(
		subscription_gate(),
		FrappeWorkspaceVisibilityStore(),
	)


def _sync_managed_workspaces(app: str | None = None) -> dict[str, dict[str, bool]]:
	if getattr(_WORKSPACE_SYNC_STATE, "active", False):
		return {}
	_WORKSPACE_SYNC_STATE.active = True
	try:
		service = workspace_visibility_service()
		if app is not None:
			decisions = service.sync_app(app)
			return {app: decisions} if decisions else {}
		return service.sync_all()
	finally:
		_WORKSPACE_SYNC_STATE.active = False


def sync_module_workspaces(app: str | None = None) -> dict[str, dict[str, bool]]:
	"""Synchronize module workspace visibility on the current site from plan capabilities."""
	return _sync_managed_workspaces(app)


def managed_subscription_apps() -> frozenset[str]:
	"""Return application names configured under `platform_subscriptions` on the current site."""
	return frozenset(app for app in _settings() if isinstance(app, str) and app not in _CORE_MODULE_APPS)


def module_workspace_visible(app: str, workspace: str | None = None) -> bool:
	"""Return whether `app`'s workspace is visible on the current site under its active plan."""
	return subscription_gate().workspace_visible(app, workspace)


def module_endpoints_open(app: str, action: str | None = None) -> bool:
	"""Return whether `app`'s endpoints are authorized under its active plan, independent of UI visibility."""
	return subscription_gate().module_open(app, action)
