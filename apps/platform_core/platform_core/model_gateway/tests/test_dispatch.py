"""Regression tests for dispatch and quota settlement."""

import unittest
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.model_gateway import adapters, gateway, ledger, routing


class DispatchTests(unittest.TestCase):
	def test_tenant_turn_output_cap_rejects_before_routing(self):
		with (
			patch.object(gateway.frappe, "conf", {"model_gateway_turn_max_output_tokens": 100}),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(None, [])) as route,
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_dispatch"),
			self.assertRaises(gateway.Denied) as failure,
		):
			gateway.complete("test", [{"role": "user", "content": "test"}], limit=101)
		self.assertEqual(failure.exception.code, "turn_output_limit_exceeded")
		route.assert_not_called()

	def test_tenant_turn_deadline_reaches_dispatch(self):
		with (
			patch.object(gateway.frappe, "conf", {"model_gateway_turn_max_seconds": 15}),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "monotonic", return_value=100),
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(None, [])),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_dispatch") as dispatch,
		):
			gateway.complete("test", [{"role": "user", "content": "test"}])
		self.assertEqual(dispatch.call_args.args[3], 115)

	def test_output_speed_controls_provider_read_time(self):
		self.assertEqual(gateway.read_timeout(2300, 50), 54)
		self.assertEqual(gateway.read_timeout(9200, 200), 54)

	def test_provider_read_and_connection_must_fit_sixty_seconds(self):
		with self.assertRaises(gateway.Denied) as failure:
			gateway.read_timeout(2301, 50)
		self.assertEqual(failure.exception.code, "output_limit_exceeds_deadline")

	def test_output_that_cannot_fit_in_route_is_rejected(self):
		with self.assertRaises(gateway.Denied) as failure:
			gateway.read_timeout(4096, 30)
		self.assertEqual(
			(failure.exception.status, failure.exception.code), (400, "output_limit_exceeds_deadline")
		)

	def test_input_reservation_uses_larger_estimate(self):
		request = gateway.policy.Request([{"role": "user", "content": "é" * 1024}], [], None, 10)
		self.assertGreater(gateway.input_token_bound(SimpleNamespace(context_size=128), request), 2048)
		self.assertEqual(gateway.input_token_bound(SimpleNamespace(context_size=4096), request), 4096)

	def test_pending_and_unknown_attempts_reserve_only_estimated_cost(self):
		account = SimpleNamespace(name="fixture", has_monthly_budget=True, currency="USD", monthly_budget=10)
		pending = SimpleNamespace(result="pending", reservation_known=1, reserved_cost="2", currency="USD")
		unknown = SimpleNamespace(result="unknown", reservation_known=1, reserved_cost="3", currency="USD")
		with patch.object(ledger, "_usage", return_value=[pending, unknown]):
			with patch.object(ledger, "now_datetime", return_value=datetime(2026, 1, 1)):
				self.assertEqual(ledger.remaining(account), Decimal(5))

	def test_gateway_refuses_when_user_or_provider_rate_limit_is_reached(self):
		account = SimpleNamespace(name="account", enabled=1)
		api = SimpleNamespace(
			name="api", account=account.name, modified="current", enabled=1,
			requests_per_minute=1, tokens_per_minute=0,
		)
		model = SimpleNamespace(context_size=4096, prices_known=0)
		target = SimpleNamespace(account=account, api=api, model=model, provider=Mock())
		request = gateway.policy.Request([{"role": "user", "content": "test"}], [], None, 12)
		for previous_attempts, user_count in (([], 30), ([Mock()], 0)):
			with (
				self.subTest(user_count=user_count),
				patch.object(gateway.frappe, "conf", {}),
				patch.object(gateway.frappe, "db", Mock(count=Mock(return_value=user_count))),
				patch.object(gateway.frappe, "session", SimpleNamespace(user="fixture")),
				patch.object(gateway, "scoped_lock"),
				patch.object(gateway, "lock_row", side_effect=[account, api, SimpleNamespace(enabled=1)]),
				patch.object(ledger, "remaining", return_value=None),
				patch.object(ledger, "now_datetime", return_value=datetime(2026, 1, 1)),
				patch.object(ledger, "_usage", return_value=previous_attempts),
				patch.object(ledger, "begin") as begin,
				self.assertRaises(gateway.Denied) as failure,
			):
				gateway._reserve(None, target, request)
			self.assertEqual(failure.exception.code, "quota_exceeded")
			begin.assert_not_called()

	def test_provider_account_budget_counts_prior_usage_for_every_user(self):
		account = SimpleNamespace(
			name="account", enabled=1, has_monthly_budget=True, monthly_budget="3", currency="USD"
		)
		api = SimpleNamespace(name="api", account=account.name, modified="current", enabled=1)
		model = SimpleNamespace(context_size=4096, prices_known=1, input_price=1, output_price=1)
		target = SimpleNamespace(account=account, api=api, model=model, provider=Mock())
		request = gateway.policy.Request([{"role": "user", "content": "test"}], [], None, 12)
		prior = SimpleNamespace(result="success", currency="USD", cost_known=1, cost="3", user="other")
		with (
			patch.object(gateway.frappe, "db", Mock()),
			patch.object(gateway.frappe, "session", SimpleNamespace(user="fixture")),
			patch.object(gateway, "scoped_lock"),
			patch.object(gateway, "lock_row", side_effect=[account, api, SimpleNamespace(enabled=1)]),
			patch.object(ledger, "now_datetime", return_value=datetime(2026, 1, 1)),
			patch.object(ledger, "_usage", return_value=[prior]) as usage,
			patch.object(ledger, "begin") as begin,
			self.assertRaises(gateway.Denied) as failure,
		):
			gateway._reserve(None, target, request)
		self.assertEqual((failure.exception.status, failure.exception.code), (503, "provider_unavailable"))
		self.assertEqual(usage.call_args.args[0]["account"], account.name)
		self.assertNotIn("user", usage.call_args.args[0])
		begin.assert_not_called()

	def test_lost_reservation_is_settled_without_calling_the_provider(self):
		target = Mock()
		target.account.has_monthly_budget = True
		entry = routing.Candidate("fixture", "fixture-model")
		with (
			patch.object(ledger, "is_pending", return_value=False),
			patch.object(ledger, "finish") as settle,
			patch.object(adapters, "complete") as send,
			self.assertRaises(gateway.Denied),
		):
			gateway._attempt(entry, target, Mock(), 30, float("inf"), "fixture-log")
		send.assert_not_called()
		self.assertEqual(settle.call_args.args[2], "not_sent")

	def test_ambiguous_timeout_cannot_fall_back_for_a_capped_account(self):
		self.assertFalse(gateway.retry_allowed("timeout", capped=True))
		self.assertTrue(gateway.retry_allowed("timeout", capped=False))

	def test_unbilled_provider_rejection_releases_estimate(self):
		target = Mock()
		entry = routing.Candidate("fixture", "fixture-model")
		with (
			patch.object(ledger, "is_pending", return_value=True),
			patch.object(ledger, "finish") as settle,
			patch.object(adapters, "complete", side_effect=adapters.GatewayError("rejected")),
		):
			gateway._attempt(entry, target, Mock(), 30, float("inf"), "fixture-log")
		self.assertEqual(settle.call_args.args[2], "not_billed")
		self.assertEqual(settle.call_args.kwargs["failure_code"], "rejected")

	def test_api_moved_to_another_account_cannot_use_old_account_quota(self):
		account = SimpleNamespace(name="original", enabled=1)
		api = SimpleNamespace(name="fixture", account="original", modified="initial")
		model = SimpleNamespace(context_size=128, prices_known=0)
		target = SimpleNamespace(account=account, api=api, model=model, provider=Mock())
		request = gateway.policy.Request([{"role": "user", "content": "test"}], [], None, 12)
		moved_api = SimpleNamespace(account="other", enabled=1, modified="moved")
		with (
			patch.object(gateway.frappe, "db", Mock()),
			patch.object(gateway.frappe, "session", SimpleNamespace(user="fixture")),
			patch.object(gateway, "scoped_lock"),
			patch.object(gateway, "lock_row", side_effect=[account, moved_api]),
			patch.object(ledger, "remaining", return_value=None),
			patch.object(ledger, "api_quota", return_value=True),
			patch.object(ledger, "site_quota", return_value=True),
			patch.object(ledger, "begin") as begin,
			self.assertRaises(gateway.Denied),
		):
			gateway._reserve(None, target, request)
		begin.assert_not_called()

	def test_denied_destination_is_a_no_send_attempt(self):
		target = Mock()
		entry = routing.Candidate("fixture", "fixture-model")
		with (
			patch.object(ledger, "is_pending", return_value=True),
			patch.object(ledger, "finish") as settle,
			patch.object(
				adapters,
				"complete",
				side_effect=adapters.GatewayError("endpoint_unavailable", may_be_billed=False),
			),
			self.assertRaises(gateway.Denied) as failure,
		):
			gateway._attempt(entry, target, Mock(), 30, float("inf"), "fixture-log")
		self.assertEqual((failure.exception.status, failure.exception.code), (503, "endpoint_unavailable"))
		self.assertEqual(settle.call_args.args[2], "not_sent")
