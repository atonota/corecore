# SPDX-License-Identifier: MIT
"""Plan snapshots, clocks, usage stores, billing periods and usage records.

Part of `platform_core.subscription` (CC-P505). Import the names from that module.
"""

# ruff: noqa: F821
# platform_core.subscription runs this file in its own namespace. Names that this file does not
# define or import come from subscription.py or from an earlier part in its _PARTS order.

import calendar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from time import time
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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
