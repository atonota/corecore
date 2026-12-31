"""Plan settings, rollout, plan events, the Press lookup, subscription periods and the grace policy.

Part of `platform_core.subscription` (CC-P505). Import the names from that module.
"""

# ruff: noqa: F821
# platform_core.subscription runs this file in its own namespace. Names that this file does not
# define or import come from subscription.py or from an earlier part in its _PARTS order.

import math
from datetime import datetime
from hashlib import sha256
from time import time
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
import requests

from platform_core.observability.request_id import outbound_headers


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
# CC-165: the site-local plan of an app that Press does not bill, keyed by app name.
ASSIGNMENTS_KEY = "platform_plan_assignments"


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
