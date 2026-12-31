"""The subscription gate, the billing-period quota service and the feature guards.

Part of `platform_core.subscription` (CC-P505). Import the names from that module.
"""

# ruff: noqa: F821
# platform_core.subscription runs this file in its own namespace. Names that this file does not
# define or import come from subscription.py or from an earlier part in its _PARTS order.

import math
from collections.abc import Mapping
from datetime import date, datetime
from functools import wraps

import frappe

from platform_core import quota_counter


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


def plan_state(app: str) -> dict:
	"""Return the site's plan and the five app states without a feature check (G-92).

	Trusted server code only. It applies no session or record permission.
	"""
	decision = _decision(app, "", "read")
	return {"plan": decision["plan"], "state": decision["state"]}
