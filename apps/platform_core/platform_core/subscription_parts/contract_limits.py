# SPDX-License-Identifier: MIT
"""Contract dates, contract limit exceptions and the contract limit service.

Part of `platform_core.subscription` (CC-P505). Import the names from that module.
"""

# ruff: noqa: F821
# platform_core.subscription runs this file in its own namespace. Names that this file does not
# define or import come from subscription.py or from an earlier part in its _PARTS order.

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import wraps
from time import time
from types import MappingProxyType
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe

from platform_core import quota_counter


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
