# SPDX-License-Identifier: MIT
"""CC-167: separate subscription quota usage by calendar billing period.

Each test runs in its own isolated cc-167 sandbox with its own tenant site, configuration,
cache entries, injected clock and Press response double. The "single operation on the first day"
(CC-167-A) and "late-arriving old period event" (CC-167-B) examples share no state.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

PACKAGE = Path(__file__).resolve().parents[1]
ISTANBUL = timezone(timedelta(hours=3))
APP = "cc167_dispatch"
FEATURE = "issue_dispatch"
DOCTYPE = "CC167 Dispatch Note"


def _real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return hasattr(loaded, "__path__")
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()


class PermissionDeniedError(Exception):
	http_status_code = 403


class ValidationFailedError(Exception):
	http_status_code = 417


def _module(name: str, **attributes) -> types.ModuleType:
	stand_in = types.ModuleType(name)
	stand_in.__dict__.update(attributes)
	return stand_in


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand-in modules when running outside a Frappe bench."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	frappe_utils = _module("frappe.utils", get_system_timezone=lambda: "Europe/Istanbul", sbool=bool)
	frappe_sync = _module("frappe.utils.synchronization", filelock=None)
	frappe_module = _module(
		"frappe",
		whitelist=decorator,
		PermissionError=PermissionDeniedError,
		ValidationError=ValidationFailedError,
		DoesNotExistError=LookupError,
		_=lambda text, context=None: text,
		utils=frappe_utils,
	)
	return {
		"frappe": frappe_module,
		"frappe.utils": frappe_utils,
		"frappe.utils.synchronization": frappe_sync,
		"frappe.custom.doctype.custom_field.custom_field": _module(
			"frappe.custom.doctype.custom_field.custom_field", create_custom_field=None
		),
		"frappe.handler": _module("frappe.handler", is_valid_http_method=lambda *_a, **_k: True),
		"frappe.installer": _module("frappe.installer", update_site_config=None),
		# CC-170: the payment notice endpoint is rate limited.
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.permissions": _module("frappe.permissions", is_system_user=lambda: True),
		"platform_core.shell.native_metadata": _module(
			"platform_core.shell.native_metadata",
			website_method_allowed=lambda *_a, **_k: True,
		),
		"requests": _module("requests", post=None, RequestException=OSError),
	}


def _load_modules():
	names = ("platform_core.subscription", "platform_core.shell.app_modules")
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in names)


subscription, app_modules = _load_modules()


class FixedClock:
	"""Deterministic clock injected into QuotaUsageService through its constructor."""

	def __init__(self, instant: datetime) -> None:
		self.instant = instant
		self.calls = 0

	def set_to(self, instant: datetime) -> None:
		self.instant = instant

	def now(self) -> datetime:
		self.calls += 1
		return self.instant


class Cc167Sandbox:
	"""Isolated cc-167 tenant sandbox. Each instance owns its site, clock, cache and Press double."""

	def __init__(
		self,
		site: str,
		*,
		instant: datetime,
		quota_limit: int = 2,
		billing_day: int = 1,
		time_zone: str = "Europe/Istanbul",
	) -> None:
		self.site = site
		self.clock = FixedClock(instant)
		self.entries: dict[str, object] = {}
		self.action_runs: list[str] = []
		self.time_zone = time_zone
		secret = uuid4().hex
		app_settings: dict[str, object] = {
			"enabled": True,
			"permission_doctype": DOCTYPE,
			"doctypes": {DOCTYPE: FEATURE},
			"plans": {
				"pro": {
					"features": [FEATURE],
					"quotas": {FEATURE: quota_limit},
				}
			},
		}
		if billing_day != 1:
			app_settings["billing_day"] = billing_day
		self.config = {
			"press_subscription_url": "https://press.example.test",
			f"sk_{APP}": secret,
			"platform_subscriptions": {APP: app_settings},
		}
		reply = {"site": site, "document_name": APP, "plan": "pro", "enabled": 1}
		self.post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"message": reply}))
		self.cache = SimpleNamespace(
			get_value=self._cache_get,
			set_value=self._cache_set,
			delete_value=lambda key: self.entries.pop(key, None),
		)
		self.frappe = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=site, response_headers={}),
			session=SimpleNamespace(user=f"member@{site}"),
			flags=SimpleNamespace(in_migrate=False, in_install=False, in_patch=False),
			cache=self.cache,
			utils=SimpleNamespace(get_system_timezone=lambda: self.time_zone),
			get_installed_apps=lambda **_options: ["frappe", "platform_core", APP],
			get_hooks=lambda *_args, **_options: {},
			log_error=Mock(),
			PermissionError=PermissionDeniedError,
			has_permission=Mock(return_value=True),
			throw=self._raise_error,
			_=lambda text, context=None: text,
		)
		self.store = subscription.CacheUsageStore(self.cache)
		self.service = subscription.QuotaUsageService(self.clock, self.store)

	@staticmethod
	def _raise_error(message, exception):
		raise exception(message)

	def _cache_get(self, key: str, **_options):
		return self.entries.get(key)

	def _cache_set(self, key: str, stored, **_options):
		self.entries[key] = stored

	def context(self):
		return (
			patch.object(subscription, "frappe", self.frappe),
			patch.object(
				subscription,
				"requests",
				SimpleNamespace(post=self.post, RequestException=OSError),
			),
			patch.object(subscription, "quota_service", return_value=self.service),
		)

	def run_operation(self, label: str = "dispatch-1") -> str:
		"""Invoke a server action guarded by the product's `require_feature` decorator."""

		@subscription.require_feature(APP, FEATURE)
		def issue_dispatch(reference: str) -> str:
			self.action_runs.append(reference)
			return reference

		frappe_patch, requests_patch, service_patch = self.context()
		with frappe_patch, requests_patch, service_patch:
			return issue_dispatch(label)

	def validate_record(self) -> None:
		"""Invoke the product's `guard_document` hook registered in hooks.py."""
		record = SimpleNamespace(doctype=DOCTYPE)
		frappe_patch, requests_patch, service_patch = self.context()
		with frappe_patch, requests_patch, service_patch:
			subscription.guard_document(record, "before_validate")

	def record_event(self, occurred_at: datetime | date | str, *, event_id: str | None = None):
		"""Deliver a usage event through the product's event entry point."""
		frappe_patch, requests_patch, service_patch = self.context()
		with frappe_patch, requests_patch, service_patch:
			return subscription.record_usage_event(
				APP,
				FEATURE,
				occurred_at=occurred_at,
				event_id=event_id,
			)

	def deliver_module_event(self, occurred_at: str, *, event_id: str | None = None):
		"""Deliver a committed ModuleEvent through the real ModuleEventBus."""
		payload: dict[str, object] = {"occurred_at": occurred_at}
		if event_id is not None:
			payload["event_id"] = event_id
		frappe_patch, requests_patch, service_patch = self.context()
		with (
			frappe_patch,
			requests_patch,
			service_patch,
			patch.object(app_modules, "frappe", self.frappe),
		):
			event = app_modules.ModuleEvent(APP, FEATURE, payload)
			callbacks: list = []
			transaction = SimpleNamespace(after_commit=SimpleNamespace(add=callbacks.append))
			bus = app_modules.ModuleEventBus(transaction)
			bus.publish(event)
			for callback in callbacks:
				callback()
		return self.status(at=occurred_at)

	def status(self, *, at: datetime | date | str | None = None):
		frappe_patch, requests_patch, service_patch = self.context()
		with frappe_patch, requests_patch, service_patch:
			return subscription.quota_status(APP, FEATURE, at=at)

	def decision(self) -> dict:
		frappe_patch, requests_patch, service_patch = self.context()
		with frappe_patch, requests_patch, service_patch:
			return subscription.feature_decision(APP, FEATURE)


class TestCC167QuotaByBillingPeriod(unittest.TestCase):
	def test_cc_167_a_first_day_single_operation_sets_new_period_counter_to_one(self):
		"""CC-167-A: after previous-period activity, one operation on day one sets the new counter to 1."""
		sandbox = Cc167Sandbox(
			"cc-167-a.example.test",
			instant=datetime(2026, 1, 31, 18, 30, tzinfo=ISTANBUL),
			quota_limit=2,
		)
		sandbox.run_operation("jan-1")
		sandbox.run_operation("jan-2")
		with self.assertRaises(PermissionDeniedError):
			sandbox.run_operation("jan-overflow")

		# Roll the calendar to the first day of the new billing period without any reset job.
		sandbox.clock.set_to(datetime(2026, 2, 1, 9, 0, tzinfo=ISTANBUL))
		completed = sandbox.run_operation("feb-first-day")

		self.assertEqual(completed, "feb-first-day")
		february = sandbox.status()
		january = sandbox.status(at=date(2026, 1, 31))
		self.assertEqual(february.period, "2026-02")
		self.assertEqual(february.used, 1)
		self.assertEqual(february.remaining, 1)
		self.assertFalse(february.exceeded)
		self.assertIn("2026-02", february.usage_key)
		self.assertNotEqual(february.usage_key, january.usage_key)
		self.assertEqual(january.period, "2026-01")
		self.assertEqual(january.used, 2)
		self.assertEqual(sandbox.action_runs, ["jan-1", "jan-2", "feb-first-day"])

	def test_cc_167_b_late_event_from_previous_period_leaves_new_quota_untouched(self):
		"""CC-167-B: a late-arriving event from the old period never consumes the new period's quota."""
		sandbox = Cc167Sandbox(
			"cc-167-b.example.test",
			instant=datetime(2026, 2, 1, 0, 15, tzinfo=ISTANBUL),
			quota_limit=1,
		)

		recorded = sandbox.deliver_module_event("2026-01-31T23:55:00+03:00", event_id="evt-jan-late-1")

		self.assertEqual(recorded.period, "2026-01")
		self.assertEqual(recorded.used, 1)
		self.assertIn("2026-01", recorded.usage_key)

		current = sandbox.status()
		self.assertEqual(current.period, "2026-02")
		self.assertEqual(current.used, 0)
		self.assertEqual(current.remaining, 1)
		self.assertFalse(current.exceeded)
		self.assertTrue(sandbox.decision()["allowed"])

		# Because the new quota was not consumed, the new period's single allowed operation succeeds.
		self.assertEqual(sandbox.run_operation("feb-allowed"), "feb-allowed")
		self.assertEqual(sandbox.status().used, 1)
		self.assertFalse(sandbox.decision()["allowed"])

	def test_two_sandboxes_keep_usage_keys_isolated_by_tenant_site(self):
		first_site = Cc167Sandbox(
			"cc-167-first.example.test",
			instant=datetime(2026, 3, 1, 10, 0, tzinfo=ISTANBUL),
			quota_limit=1,
		)
		second_site = Cc167Sandbox(
			"cc-167-second.example.test",
			instant=datetime(2026, 3, 1, 10, 0, tzinfo=ISTANBUL),
			quota_limit=1,
		)
		first_site.run_operation("only-first")
		self.assertEqual(first_site.status().used, 1)
		self.assertEqual(second_site.status().used, 0)
		self.assertNotEqual(first_site.status().usage_key, second_site.status().usage_key)

	def test_constructor_requires_explicit_clock_and_store_services(self):
		store = subscription.CacheUsageStore(
			SimpleNamespace(get_value=lambda *_a, **_k: None, set_value=lambda *_a, **_k: None)
		)
		clock = FixedClock(datetime(2026, 2, 1, 0, 0, tzinfo=UTC))
		with self.assertRaises(subscription.MissingServiceError):
			subscription.QuotaUsageService(None, store)
		with self.assertRaises(subscription.MissingServiceError):
			subscription.QuotaUsageService(clock, None)
		with self.assertRaises(subscription.MissingServiceError):
			subscription.CacheUsageStore(None)

	def test_calendar_computes_istanbul_rollover_year_end_and_short_month_anchors(self):
		# 2026-01-31T21:30Z is already 2026-02-01T00:30+03:00 in Europe/Istanbul.
		calendar_tr = subscription.BillingCalendar("Europe/Istanbul")
		period_tr = calendar_tr.period_for(datetime(2026, 1, 31, 21, 30, tzinfo=UTC))
		self.assertEqual(period_tr.code, "2026-02")
		self.assertEqual((period_tr.start, period_tr.next_start), (date(2026, 2, 1), date(2026, 3, 1)))

		december = calendar_tr.period_for(datetime(2026, 12, 31, 23, 59, tzinfo=ISTANBUL))
		january = calendar_tr.period_for(datetime(2027, 1, 1, 0, 0, tzinfo=ISTANBUL))
		self.assertEqual((december.code, january.code), ("2026-12", "2027-01"))
		self.assertEqual(december.next_start, date(2027, 1, 1))

		anchored = subscription.BillingCalendar("Europe/Istanbul", anchor_day=31)
		feb_non_leap = anchored.period_for(date(2026, 2, 28))
		self.assertEqual(
			(feb_non_leap.start, feb_non_leap.next_start), (date(2026, 2, 28), date(2026, 3, 31))
		)
		before_anchor = anchored.period_for(date(2026, 2, 27))
		self.assertEqual(
			(before_anchor.start, before_anchor.next_start), (date(2026, 1, 31), date(2026, 2, 28))
		)

	def test_record_gate_and_duplicate_late_event_respect_period_quota(self):
		sandbox = Cc167Sandbox(
			"cc-167-doc.example.test",
			instant=datetime(2026, 4, 1, 8, 0, tzinfo=ISTANBUL),
			quota_limit=1,
		)
		sandbox.record_event("2026-03-31T23:59:00+03:00", event_id="dup-1")
		sandbox.record_event("2026-03-31T23:59:00+03:00", event_id="dup-1")
		self.assertEqual(sandbox.status(at=date(2026, 3, 31)).used, 1)
		self.assertEqual(sandbox.status().used, 0)

		sandbox.validate_record()
		self.assertEqual(sandbox.status().used, 1)
		with self.assertRaises(PermissionDeniedError):
			sandbox.validate_record()

	def test_future_event_and_unauthorized_decision_calls_are_rejected(self):
		sandbox = Cc167Sandbox(
			"cc-167-guard.example.test",
			instant=datetime(2026, 2, 1, 12, 0, tzinfo=ISTANBUL),
			quota_limit=2,
		)
		with self.assertRaises(ValueError):
			sandbox.record_event("2026-03-01T00:00:00+03:00")

		sandbox.frappe.session.user = "Guest"
		with self.assertRaises(PermissionDeniedError):
			sandbox.decision()

		sandbox.frappe.session.user = "outsider@cc-167-guard.example.test"
		sandbox.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionDeniedError):
			sandbox.decision()

	def test_module_dispatcher_and_atomic_redis_store_enforce_period_quota(self):
		sandbox = Cc167Sandbox(
			"cc-167-module.example.test",
			instant=datetime(2026, 5, 1, 10, 0, tzinfo=ISTANBUL),
			quota_limit=1,
		)
		sandbox.frappe.get_newargs = lambda _fn, kwargs: kwargs
		dispatcher = app_modules.LocalModuleDispatcher(app_modules.MonotonicClock())
		frappe_patch, requests_patch, service_patch = sandbox.context()
		with (
			frappe_patch,
			requests_patch,
			service_patch,
			patch.object(app_modules, "frappe", sandbox.frappe),
		):
			command = app_modules.ModuleCommand(APP, FEATURE, {"reference": "may-1"})
			dispatched = dispatcher.run(lambda reference: reference, command)
			self.assertEqual(dispatched, "may-1")
			with self.assertRaises(PermissionDeniedError):
				dispatcher.run(lambda reference: reference, command)
		self.assertEqual(sandbox.status().used, 1)

		redis_counters: dict[str, int] = {}
		redis_claims: set[str] = set()
		redis_expiries: dict[str, int] = {}
		atomic_cache = SimpleNamespace(
			make_key=lambda key: f"site|{key}",
			get=lambda key: redis_counters.get(key),
			incrby=lambda key, delta: (
				redis_counters.__setitem__(key, redis_counters.get(key, 0) + delta) or redis_counters[key]
			),
			expire=lambda key, ttl: redis_expiries.__setitem__(key, ttl),
			set=lambda key, _marker, ex=None, nx=False: (
				False if (nx and key in redis_claims) else (redis_claims.add(key) or True)
			),
		)
		atomic_store = subscription.CacheUsageStore(atomic_cache)
		key = subscription.usage_key("cc-167-redis.example.test", APP, FEATURE, "2026-05")
		self.assertEqual(atomic_store.read_count(key), 0)
		self.assertEqual(atomic_store.add_count(key, 1, expires_in_sec=3600), 1)
		self.assertEqual(redis_expiries[f"site|{key}"], 3600)
		self.assertTrue(atomic_store.claim_event("evt:1", expires_in_sec=3600))
		self.assertFalse(atomic_store.claim_event("evt:1", expires_in_sec=3600))


if __name__ == "__main__":
	unittest.main()
