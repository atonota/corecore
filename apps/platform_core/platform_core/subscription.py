"""Site-local Marketplace plan and application feature decisions."""

import math
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from time import time
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
import requests

CACHE_SECONDS = 60
_CACHE_PREFIX = "platform_core:subscription"
_GENERATION_KEY = f"{_CACHE_PREFIX}:generation"
# Frappe skips validation hooks for these site maintenance steps only.
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
_PRESS_METHOD = "/api/method/press.api.developer.marketplace.get_subscription_info"


@dataclass(frozen=True, slots=True)
class PlanSnapshot:
	"""Site-bound subscription state of one application."""

	plan: str | None
	subscribed: bool
	suspended: bool
	payment_due_at: float | None = None
	due_invalid: bool = False


class SubscriptionClock:
	"""Production clock for subscription and grace period checks."""

	def now(self) -> float:
		return float(time())


def _settings() -> dict:
	configured = frappe.conf.get("platform_subscriptions", {})
	return configured if isinstance(configured, dict) else {}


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
		if len(cached) == 5:
			plan, subscribed, suspended, payment_due_at, due_invalid = cached
			return PlanSnapshot(plan, bool(subscribed), bool(suspended), payment_due_at, bool(due_invalid))
		if len(cached) == 3:
			plan, subscribed, suspended = cached
			return PlanSnapshot(plan, bool(subscribed), bool(suspended))
	return None


def _encode_snapshot(snapshot: PlanSnapshot) -> tuple[str | None, bool, bool, float | None, bool]:
	return (
		snapshot.plan,
		snapshot.subscribed,
		snapshot.suspended,
		snapshot.payment_due_at,
		snapshot.due_invalid,
	)


class PressSubscriptionProvider:
	"""Fetch and cache the current site's application plan from the subscription service."""

	def __init__(self, post_request=None) -> None:
		self._post_request = post_request

	def _fetch(self, app: str) -> PlanSnapshot | None:
		base = frappe.conf.get("press_subscription_url")
		secret = frappe.conf.get(f"sk_{app}")
		if not base or not secret:
			return None

		post_callable = self._post_request if self._post_request is not None else requests.post
		try:
			url = urlsplit(base)
			if url.scheme != "https" or not url.hostname or url.username or url.password:
				return None
			if url.query or url.fragment or url.path not in {"", "/"}:
				return None
			response = post_callable(
				base.rstrip("/") + _PRESS_METHOD,
				json={"secret_key": secret},
				timeout=3,
				allow_redirects=False,
			)
			if response.status_code == 401:
				# Press accepts the subscription key only while its Subscription is enabled.
				return PlanSnapshot(None, False, True)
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
		payment_due_at, due_invalid = _parse_timestamp(subscription_info.get("payment_due_at"))
		return PlanSnapshot(
			plan=plan,
			subscribed=bool(enabled),
			suspended=not enabled,
			payment_due_at=payment_due_at,
			due_invalid=due_invalid,
		)

	def snapshot(self, app: str) -> PlanSnapshot:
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

	def decide(self, app: str, feature: str, operation: str) -> dict:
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
				active_features = _feature_codes(plan_rules.get("features"))
			elif plan_rules is not None and "paid_features" in plan_rules:
				raw_paid = plan_rules["paid_features"]
				if isinstance(raw_paid, (list, tuple)):
					paid_codes = _feature_codes(raw_paid)
					active_features = _feature_codes(plan_rules.get("features")) - paid_codes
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
			active_features = _feature_codes(plan_rules.get("features")) if plan_rules else frozenset()

		read_only = bool(managed and (trial_ended or (plan_rules and plan_rules.get("read_only"))))
		# A cached plan cannot grant access after suspension or a rejected subscription key.
		entitled = bool(enabled and subscribed and isinstance(feature, str) and feature in active_features)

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

		return {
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
		}

	def has_feature(self, app: str, feature: str, *, operation: str = "write") -> bool:
		return self.decide(app, feature, operation)["allowed"]

	def plan_state(self, app: str) -> dict:
		decision = self.decide(app, "", "read")
		return {"plan": decision["plan"], "state": decision["state"]}


def subscription_gate() -> SubscriptionGate:
	"""Build the production subscription gate with the external provider and server clock."""
	return SubscriptionGate(PressSubscriptionProvider(), SubscriptionClock())


def _decision(app: str, feature: str, operation: str) -> dict:
	return subscription_gate().decide(app, feature, operation)


def has_feature(app: str, feature: str, *, operation: str = "write") -> bool:
	"""Check the application gate. This is independent of record permissions."""
	return subscription_gate().has_feature(app, feature, operation=operation)


def require_feature(app: str, feature: str, *, operation: str = "write"):
	"""Apply the gate to a server action before running its existing handler."""

	def decorate(function):
		@wraps(function)
		def guarded(*args, **kwargs):
			if not has_feature(app, feature, operation=operation):
				raise frappe.PermissionError(frappe._("This feature is unavailable for this action."))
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
		if not isinstance(settings, dict):
			continue
		doctypes = settings.get("doctypes")
		feature = doctypes.get(doc.doctype) if isinstance(doctypes, dict) else None
		if feature and not has_feature(app, feature):
			raise frappe.PermissionError(
				frappe._("This application is read-only. Upgrade the plan to change records.")
			)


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
	return subscription_gate().plan_state(app)
