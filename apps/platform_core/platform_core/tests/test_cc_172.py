# SPDX-License-Identifier: MIT
"""CC-172: preserve paid entitlements during the plan's payment grace period.

Expected behaviour comes from task CC-172:

- CC-172-A ("customer within the grace period"): while an overdue payment is still inside the
  plan's configured grace period, paid entitlements remain open until the end of that period.
- CC-172-B ("grace period expired"): once the grace period ends, only paid entitlements close
  and existing customer records remain untouched.

Each example runs in its own isolated cc-172 sandbox with its own site, cache, user, clock,
record store and subscription provider stand-in, so the two examples share no state.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

APP = "workspace_notes"
FREE_FEATURE = "note_storage"
PAID_FEATURE = "workflow_automation"
FREE_DOCTYPE = "CC172 Note"
PAID_DOCTYPE = "CC172 Automation"

ALL_OPEN = {
	"installed": True,
	"subscribed": True,
	"enabled": True,
	"suspended": False,
	"read_only": False,
}


class PermissionDeniedError(Exception):
	http_status_code = 403


def _load_subscription():
	missing_modules = {}
	if "frappe" not in sys.modules and importlib.util.find_spec("frappe") is None:
		frappe_stand_in = types.ModuleType("frappe")
		frappe_stand_in.PermissionError = PermissionDeniedError
		frappe_stand_in._ = lambda message, *args, **kwargs: message
		frappe_stand_in.whitelist = lambda **options: lambda function: function
		missing_modules["frappe"] = frappe_stand_in
		# CC-170: the payment notice endpoint is rate limited.
		rate_limiter_stand_in = types.ModuleType("frappe.rate_limiter")
		rate_limiter_stand_in.rate_limit = lambda **options: lambda function: function
		missing_modules["frappe.rate_limiter"] = rate_limiter_stand_in
	if "requests" not in sys.modules and importlib.util.find_spec("requests") is None:
		requests_stand_in = types.ModuleType("requests")
		requests_stand_in.RequestException = OSError
		requests_stand_in.post = Mock()
		missing_modules["requests"] = requests_stand_in
	if not missing_modules:
		return importlib.import_module("platform_core.subscription")
	with patch.dict(sys.modules, missing_modules):
		return importlib.import_module("platform_core.subscription")


subscription = _load_subscription()


class ManualClock:
	"""Isolated clock service injected into the subscription gate."""

	def __init__(self, current: float) -> None:
		self.current = float(current)
		self.reads = 0

	def now(self) -> float:
		self.reads += 1
		return self.current


class DatetimeClock:
	"""Clock service returning a time zone-aware datetime instant."""

	def __init__(self, instant: datetime) -> None:
		self.instant = instant

	def now(self) -> datetime:
		return self.instant


class CC172Sandbox:
	"""Isolated cc-172 company site with its own config, cache, store and provider stand-in."""

	def __init__(
		self,
		*,
		site: str,
		user: str,
		current_time: float,
		plan: str = "team",
		payment_due_at=None,
		grace_period_seconds: int | None = 259200,
		free_plan: str | None = "free",
		paid_features: list[str] | None = None,
	) -> None:
		self.site = site
		self.clock = ManualClock(current_time)
		self.subscription_key = uuid4().hex
		self.cache_entries: dict[tuple[str, str], tuple[object, float]] = {}
		self.records: dict[str, list[dict[str, str]]] = {
			FREE_DOCTYPE: [],
			PAID_DOCTYPE: [],
		}
		plans: dict[str, dict] = {}
		if free_plan is not None:
			plans[free_plan] = {"features": [FREE_FEATURE]}
		team_rules: dict[str, object] = {
			"features": [FREE_FEATURE, PAID_FEATURE] if free_plan or paid_features else [PAID_FEATURE],
		}
		if grace_period_seconds is not None:
			team_rules["grace_period_seconds"] = grace_period_seconds
		if paid_features is not None:
			team_rules["paid_features"] = list(paid_features)
		plans[plan] = team_rules

		app_settings: dict[str, object] = {
			"enabled": True,
			"permission_doctype": FREE_DOCTYPE,
			"doctypes": {
				FREE_DOCTYPE: FREE_FEATURE,
				PAID_DOCTYPE: PAID_FEATURE,
			},
			"plans": plans,
		}
		if free_plan is not None:
			app_settings["free_plan"] = free_plan

		self.config: dict[str, object] = {
			"press_subscription_url": "https://billing.example.test",
			f"sk_{APP}": self.subscription_key,
			"platform_subscriptions": {APP: app_settings},
		}
		self.provider_payload: dict[str, object] = {
			"site": site,
			"document_name": APP,
			"plan": plan,
			"enabled": 1,
		}
		if payment_due_at is not None:
			self.provider_payload["payment_due_at"] = payment_due_at

		self.status_code = 200
		self.post = Mock(side_effect=self._answer_subscription_request)
		self.frappe = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=site, response_headers={}),
			session=SimpleNamespace(user=user),
			flags=SimpleNamespace(in_migrate=False, in_install=False, in_patch=False),
			cache=SimpleNamespace(
				get_value=self._cache_get,
				set_value=self._cache_set,
				delete_value=self._cache_delete,
			),
			utils=SimpleNamespace(get_system_timezone=lambda: "Europe/Istanbul"),
			get_installed_apps=Mock(return_value=["frappe", "platform_core", APP]),
			PermissionError=PermissionDeniedError,
			has_permission=Mock(return_value=True),
			throw=self._raise_permission,
			_=lambda message, *args, **kwargs: message,
			whitelist=lambda **options: lambda function: function,
		)

	def _answer_subscription_request(self, *args, **kwargs):
		return SimpleNamespace(
			status_code=self.status_code,
			json=lambda: {"message": dict(self.provider_payload)},
		)

	def _raise_permission(self, message, exception_type=PermissionDeniedError):
		raise exception_type(message)

	def _cache_get(self, key: str, **options):
		snapshot, expires_at = self.cache_entries.get((self.frappe.local.site, key), (None, 0.0))
		return snapshot if self.clock.current < expires_at else None

	def _cache_set(self, key: str, snapshot, expires_in_sec: int | None = None):
		ttl = expires_in_sec if expires_in_sec is not None else 10000
		self.cache_entries[(self.frappe.local.site, key)] = (snapshot, self.clock.current + ttl)

	def _cache_delete(self, key: str):
		self.cache_entries.pop((self.frappe.local.site, key), None)

	def _context(self) -> ExitStack:
		stack = ExitStack()
		stack.enter_context(patch.object(subscription, "frappe", self.frappe))
		stack.enter_context(
			patch.object(
				subscription,
				"requests",
				SimpleNamespace(post=self.post, RequestException=OSError),
			)
		)
		stack.enter_context(patch.object(subscription, "time", self.clock.now))
		return stack

	def feature_decision(self, feature: str, operation: str = "write") -> dict:
		with self._context():
			return subscription.feature_decision(APP, feature, operation)

	def plan_state(self) -> dict:
		with self._context():
			return subscription.plan_state(APP)

	def run_paid_action(self, label: str = "paid-step") -> str:
		@subscription.require_feature(APP, PAID_FEATURE)
		def execute_automation() -> str:
			return f"executed:{label}"

		with self._context():
			return execute_automation()

	def run_paid_read(self) -> str:
		@subscription.require_feature(APP, PAID_FEATURE, operation="read")
		def read_automation() -> str:
			return "automation-summary"

		with self._context():
			return read_automation()

	def run_free_action(self, title: str = "note") -> str:
		@subscription.require_feature(APP, FREE_FEATURE)
		def write_note() -> str:
			return f"saved:{title}"

		with self._context():
			return write_note()

	def export_records(self) -> dict[str, list[dict[str, str]]]:
		@subscription.require_feature(APP, PAID_FEATURE, operation="export")
		def run_export() -> dict[str, list[dict[str, str]]]:
			return {doctype: list(rows) for doctype, rows in self.records.items()}

		with self._context():
			return run_export()

	def create_record(self, doctype: str, title: str) -> dict[str, str]:
		doc = SimpleNamespace(doctype=doctype, title=title)
		with self._context():
			subscription.guard_document(doc, "before_validate")
		saved = {"doctype": doctype, "title": title}
		self.records[doctype].append(saved)
		return saved

	def guard_event(self, doctype: str, event: str) -> None:
		doc = SimpleNamespace(doctype=doctype)
		with self._context():
			subscription.guard_document(doc, event)

	def invalidate_cache(self) -> None:
		with self._context():
			subscription.subscription_update_hook()


class CC172WithinGraceCustomerTest(unittest.TestCase):
	"""CC-172-A: an overdue customer within the plan's grace period keeps paid entitlements."""

	def setUp(self) -> None:
		self.due_at = 1_000_000
		self.grace_seconds = 259_200
		self.sandbox = CC172Sandbox(
			site="cc172-within-grace.example.test",
			user="member@cc172-a.example.test",
			current_time=self.due_at,
			payment_due_at=self.due_at,
			grace_period_seconds=self.grace_seconds,
		)

	def test_cc_172_a_paid_entitlements_stay_open_until_grace_period_ends(self) -> None:
		# Start of the overdue window: paid rights stay active.
		initial_decision = self.sandbox.feature_decision(PAID_FEATURE)
		self.assertTrue(initial_decision["allowed"])
		self.assertEqual(
			initial_decision["operations"],
			{"read": True, "write": True, "export": True},
		)
		self.assertIsNone(initial_decision["read_only_reason"])
		self.assertEqual(initial_decision["plan"], "team")
		self.assertEqual(initial_decision["state"], ALL_OPEN)
		self.assertEqual(self.sandbox.run_paid_action("first"), "executed:first")
		self.sandbox.create_record(PAID_DOCTYPE, "Rule at grace start")

		# Last second before the grace deadline: paid rights remain intact.
		self.sandbox.clock.current = self.due_at + self.grace_seconds - 1
		final_second_decision = self.sandbox.feature_decision(PAID_FEATURE)
		self.assertTrue(final_second_decision["allowed"])
		self.assertEqual(final_second_decision["plan"], "team")
		self.assertEqual(self.sandbox.plan_state(), {"plan": "team", "state": ALL_OPEN})
		self.assertEqual(self.sandbox.run_paid_action("last-second"), "executed:last-second")
		self.assertEqual(self.sandbox.run_paid_read(), "automation-summary")
		self.sandbox.create_record(PAID_DOCTYPE, "Rule before grace ends")
		self.assertEqual(len(self.sandbox.records[PAID_DOCTYPE]), 2)

	def test_cc_172_a_grace_period_comes_from_each_plan_definition(self) -> None:
		plans = self.sandbox.config["platform_subscriptions"][APP]["plans"]
		plans["starter"] = {
			"features": [FREE_FEATURE, PAID_FEATURE],
			"grace_period_seconds": 86_400,
		}
		# At +100,000 seconds, "team" (259,200 s) is still within grace while "starter" (86,400 s) is past it.
		self.sandbox.clock.current = self.due_at + 100_000
		self.assertTrue(self.sandbox.feature_decision(PAID_FEATURE)["allowed"])

		self.sandbox.provider_payload["plan"] = "starter"
		self.sandbox.invalidate_cache()
		self.assertFalse(self.sandbox.feature_decision(PAID_FEATURE)["allowed"])
		self.assertTrue(self.sandbox.feature_decision(FREE_FEATURE)["allowed"])

	def test_cc_172_a_iso_due_timestamp_and_site_permissions_are_enforced(self) -> None:
		self.sandbox.provider_payload["payment_due_at"] = "2026-12-20T09:00:00+03:00"
		due_epoch = datetime.fromisoformat("2026-12-20T09:00:00+03:00").timestamp()
		self.sandbox.clock.current = due_epoch + self.grace_seconds - 30
		self.sandbox.invalidate_cache()
		self.assertTrue(self.sandbox.feature_decision(PAID_FEATURE)["allowed"])

		# Company site and record permissions still govern the endpoint during grace.
		self.sandbox.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionDeniedError):
			self.sandbox.feature_decision(PAID_FEATURE)


class CC172ExpiredGracePeriodTest(unittest.TestCase):
	"""CC-172-B: once the grace period expires, paid rights close without deleting data."""

	def setUp(self) -> None:
		self.due_at = 2_000_000
		self.grace_seconds = 600
		self.sandbox = CC172Sandbox(
			site="cc172-grace-expired.example.test",
			user="member@cc172-b.example.test",
			current_time=self.due_at + 120,
			payment_due_at=self.due_at,
			grace_period_seconds=self.grace_seconds,
		)

	def test_cc_172_b_expired_grace_closes_only_paid_entitlements_without_deleting_records(self) -> None:
		# Customer creates records while still inside the grace window.
		saved_note = self.sandbox.create_record(FREE_DOCTYPE, "Quarterly checklist")
		saved_automation = self.sandbox.create_record(PAID_DOCTYPE, "Nightly reminder")
		self.assertEqual(self.sandbox.run_paid_action("during-grace"), "executed:during-grace")

		# Advance clock to the exact end of the grace period (while provider cache is still warm).
		self.sandbox.clock.current = self.due_at + self.grace_seconds

		paid_decision = self.sandbox.feature_decision(PAID_FEATURE)
		self.assertFalse(paid_decision["allowed"])
		self.assertEqual(
			paid_decision["operations"],
			{"read": False, "write": False, "export": True},
		)
		self.assertEqual(paid_decision["plan"], "free")

		with self.assertRaises(PermissionDeniedError):
			self.sandbox.run_paid_action("after-grace")
		with self.assertRaises(PermissionDeniedError):
			self.sandbox.run_paid_read()
		for write_event in ("before_validate", "before_cancel", "before_update_after_submit", "before_rename"):
			with self.subTest(event=write_event), self.assertRaises(PermissionDeniedError):
				self.sandbox.guard_event(PAID_DOCTYPE, write_event)

		# Only paid entitlements are restricted: free plan features and export remain open.
		free_decision = self.sandbox.feature_decision(FREE_FEATURE)
		self.assertTrue(free_decision["allowed"])
		self.assertEqual(
			free_decision["operations"],
			{"read": True, "write": True, "export": True},
		)
		self.assertIsNone(free_decision["read_only_reason"])
		self.assertEqual(self.sandbox.plan_state(), {"plan": "free", "state": ALL_OPEN})
		self.assertEqual(self.sandbox.run_free_action("follow-up"), "saved:follow-up")
		follow_up_note = self.sandbox.create_record(FREE_DOCTYPE, "Follow-up note")

		# Existing records are preserved untouched and remain exportable.
		self.assertEqual(self.sandbox.records[PAID_DOCTYPE], [saved_automation])
		self.assertEqual(self.sandbox.records[FREE_DOCTYPE], [saved_note, follow_up_note])
		exported = self.sandbox.export_records()
		self.assertEqual(exported[PAID_DOCTYPE], [saved_automation])
		self.assertEqual(exported[FREE_DOCTYPE], [saved_note, follow_up_note])

	def test_cc_172_b_explicit_paid_features_close_while_base_features_remain_open(self) -> None:
		isolated = CC172Sandbox(
			site="cc172-paid-subset.example.test",
			user="member@cc172-subset.example.test",
			current_time=3_000_000,
			payment_due_at=3_000_000,
			grace_period_seconds=300,
			free_plan=None,
			paid_features=[PAID_FEATURE],
		)
		saved_automation = isolated.create_record(PAID_DOCTYPE, "Escalation rule")
		isolated.clock.current = 3_000_300

		self.assertFalse(isolated.feature_decision(PAID_FEATURE)["allowed"])
		self.assertTrue(isolated.feature_decision(FREE_FEATURE)["allowed"])
		self.assertIsNone(isolated.plan_state()["plan"])
		isolated.create_record(FREE_DOCTYPE, "Base note after expiry")
		self.assertEqual(isolated.records[PAID_DOCTYPE], [saved_automation])

	def test_cc_172_b_paid_only_plan_closes_paid_features_and_keeps_export_and_records(self) -> None:
		isolated = CC172Sandbox(
			site="cc172-paid-only.example.test",
			user="member@cc172-paid-only.example.test",
			current_time=4_000_000,
			payment_due_at=4_000_000,
			grace_period_seconds=120,
			free_plan=None,
		)
		saved_automation = isolated.create_record(PAID_DOCTYPE, "Approval step")
		isolated.clock.current = 4_000_120

		decision = isolated.feature_decision(PAID_FEATURE)
		self.assertFalse(decision["allowed"])
		self.assertEqual(decision["operations"], {"read": False, "write": False, "export": True})
		self.assertIsNone(decision["plan"])
		self.assertFalse(decision["state"]["subscribed"])
		self.assertFalse(decision["state"]["suspended"])
		self.assertEqual(isolated.export_records()[PAID_DOCTYPE], [saved_automation])

	def test_cc_172_b_malformed_due_timestamp_or_grace_period_fails_closed(self) -> None:
		for bad_due in ("not-a-timestamp", "", True, []):
			with self.subTest(payment_due_at=bad_due):
				isolated = CC172Sandbox(
					site="cc172-bad-due.example.test",
					user="member@cc172-bad-due.example.test",
					current_time=5_000_000,
					payment_due_at=bad_due,
					grace_period_seconds=600,
				)
				self.assertFalse(isolated.feature_decision(PAID_FEATURE)["allowed"])
				self.assertTrue(isolated.feature_decision(FREE_FEATURE)["allowed"])

		for bad_grace in (-1, "600", True, 1.5):
			with self.subTest(grace_period_seconds=bad_grace):
				isolated = CC172Sandbox(
					site="cc172-bad-grace.example.test",
					user="member@cc172-bad-grace.example.test",
					current_time=5_000_000,
					payment_due_at=5_000_000,
					grace_period_seconds=bad_grace,  # type: ignore[arg-type]
				)
				self.assertFalse(isolated.feature_decision(PAID_FEATURE)["allowed"])
				self.assertTrue(isolated.feature_decision(FREE_FEATURE)["allowed"])

	def test_cc_172_b_provider_suspension_closes_access_even_inside_grace_window(self) -> None:
		self.sandbox.status_code = 401
		self.sandbox.invalidate_cache()
		decision = self.sandbox.feature_decision(PAID_FEATURE)
		self.assertFalse(decision["allowed"])
		self.assertTrue(decision["state"]["suspended"])
		self.assertEqual(decision["read_only_reason"], "suspended")


class CC172ConstructorInjectionTest(unittest.TestCase):
	"""OOP services receive their collaborators through the constructor."""

	def test_subscription_gate_uses_injected_provider_and_clock(self) -> None:
		due_epoch = datetime(2026, 12, 20, 12, 0, tzinfo=UTC).timestamp()

		class StaticProvider:
			def __init__(self) -> None:
				self.calls: list[str] = []

			def snapshot(self, app_name: str):
				self.calls.append(app_name)
				return subscription.PlanSnapshot(
					plan="team",
					subscribed=True,
					suspended=False,
					payment_due_at=due_epoch,
				)

		sandbox = CC172Sandbox(
			site="cc172-oop.example.test",
			user="member@cc172-oop.example.test",
			current_time=due_epoch,
			grace_period_seconds=3600,
		)
		provider = StaticProvider()
		within_clock = DatetimeClock(datetime(2026, 12, 20, 12, 30, tzinfo=UTC))
		expired_clock = DatetimeClock(datetime(2026, 12, 20, 13, 0, tzinfo=UTC))

		with patch.object(subscription, "frappe", sandbox.frappe):
			within_gate = subscription.SubscriptionGate(provider, within_clock)
			self.assertTrue(within_gate.has_feature(APP, PAID_FEATURE))

			expired_gate = subscription.SubscriptionGate(provider, expired_clock)
			self.assertFalse(expired_gate.has_feature(APP, PAID_FEATURE))
			self.assertTrue(expired_gate.has_feature(APP, FREE_FEATURE))

		self.assertEqual(provider.calls, [APP, APP, APP])
		sandbox.post.assert_not_called()

	def test_subscription_gate_rejects_missing_collaborators(self) -> None:
		valid_clock = ManualClock(1000.0)
		valid_provider = SimpleNamespace(
			snapshot=lambda app_name: subscription.PlanSnapshot(None, False, False)
		)
		for missing_provider in (None, object()):
			with self.subTest(provider=missing_provider), self.assertRaises(TypeError):
				subscription.SubscriptionGate(missing_provider, valid_clock)
		for missing_clock in (None, object()):
			with self.subTest(clock=missing_clock), self.assertRaises(TypeError):
				subscription.SubscriptionGate(valid_provider, missing_clock)


if __name__ == "__main__":
	unittest.main()
