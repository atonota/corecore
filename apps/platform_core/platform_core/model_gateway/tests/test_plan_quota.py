# SPDX-License-Identifier: MIT
"""G-92: the site's plan sets a monthly AI message and token quota. The gateway measures and enforces it.

The limits are the project owner's values. They live in the site configuration, so these tests use
made-up numbers. The test needs no bench: Frappe, the ledger and the subscription gate are stand-ins.
"""

import importlib.util
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / "plan_quota.py"
BILLED = ("pending", "unknown", "upstream", "timeout", "invalid_response", "rejected", "success", "resolved")
ACTIVE = {"installed": True, "subscribed": True, "enabled": True, "suspended": False, "read_only": False}


class PermissionDeniedError(Exception):
	http_status_code = 403


class GatewayDeniedError(Exception):
	def __init__(self, status, code):
		super().__init__(code)
		self.status = status
		self.code = code


def module(name, **attributes):
	stand_in = ModuleType(name)
	vars(stand_in).update(attributes)
	return stand_in


def row(*, known=True, tokens_in=0, tokens_out=0, reserved=0):
	return SimpleNamespace(
		usage_known=int(known), input_tokens=tokens_in, output_tokens=tokens_out, reserved_tokens=reserved
	)


class PlanQuotaTest(unittest.TestCase):
	def setUp(self):
		self.config = {
			"platform_ai_quota_app": "assistant",
			"platform_subscriptions": {
				"assistant": {
					"plans": {
						"team": {
							"features": ["chat"],
							"ai_quota": {"monthly_messages": 3, "monthly_tokens": 100},
						},
						"empty": {"features": ["chat"]},
					}
				}
			},
		}
		self.rows = []
		self.usage = Mock(side_effect=lambda filters: iter(self.rows))
		self.plan = {"plan": "team", "state": dict(ACTIVE)}
		self.plan_state = Mock(side_effect=lambda app: self.plan)
		self.require_user = Mock()
		self.now = datetime(2026, 12, 22, 14, 30, 5)
		frappe = module(
			"frappe",
			conf=self.config,
			_=self.translate,
			PermissionError=PermissionDeniedError,
		)
		ledger = module("platform_core.model_gateway.ledger", _usage=self.usage, POTENTIALLY_BILLED=BILLED)
		policy = module(
			"platform_core.model_gateway.policy", Denied=GatewayDeniedError, require_user=self.require_user
		)
		subscription = module("platform_core.subscription", plan_state=self.plan_state)
		stand_ins = {
			"frappe": frappe,
			"frappe.utils": module("frappe.utils", now_datetime=lambda: self.now),
			"platform_core": module("platform_core", subscription=subscription),
			"platform_core.subscription": subscription,
			"platform_core.model_gateway": module(
				"platform_core.model_gateway", ledger=ledger, policy=policy, __path__=[]
			),
			"platform_core.model_gateway.ledger": ledger,
			"platform_core.model_gateway.policy": policy,
		}
		spec = importlib.util.spec_from_file_location("plan_quota_under_test", SOURCE)
		self.quota = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, stand_ins):
			spec.loader.exec_module(self.quota)

	def translate(self, text, context=None):
		self.assertEqual(context, "platform_core.model_gateway")
		return text

	def limit(self, **values):
		self.config["platform_subscriptions"]["assistant"]["plans"]["team"]["ai_quota"] = values

	def assert_quota_exceeded(self, tokens):
		with self.assertRaises(GatewayDeniedError) as denied:
			self.quota.reserve(tokens)
		self.assertEqual((denied.exception.status, denied.exception.code), (429, "quota_exceeded"))

	def test_site_without_a_quota_app_keeps_the_current_behavior(self):
		del self.config["platform_ai_quota_app"]
		self.assertFalse(self.quota.applies())
		self.assertIsNone(self.quota.reserve(10**9))
		self.plan_state.assert_not_called()
		self.usage.assert_not_called()

	def test_call_within_the_plan_quota_passes(self):
		self.rows = [row(tokens_in=20, tokens_out=10)]
		self.assertTrue(self.quota.applies())
		self.assertIsNone(self.quota.reserve(70))
		self.plan_state.assert_called_once_with("assistant")

	def test_counter_reads_only_billed_attempts_of_this_month(self):
		self.quota.reserve(1)
		filters = self.usage.call_args.args[0]
		self.assertEqual(filters["attempted_at"], [">=", datetime(2026, 12, 1)])
		self.assertEqual(filters["result"], ["in", BILLED])
		self.assertNotIn("not_sent", filters["result"][1])
		self.assertNotIn("not_billed", filters["result"][1])

	def test_message_limit_stops_the_next_call(self):
		self.rows = [row(), row()]
		self.quota.reserve(1)
		self.rows.append(row())
		self.assert_quota_exceeded(1)

	def test_token_limit_counts_the_reservation_of_the_new_call(self):
		self.rows = [row(tokens_in=30, tokens_out=20)]
		self.quota.reserve(50)
		self.assert_quota_exceeded(51)

	def test_unsettled_attempt_counts_its_reserved_tokens(self):
		self.rows = [row(known=False, reserved=90)]
		self.quota.reserve(10)
		self.assert_quota_exceeded(11)

	def test_limits_come_from_the_plan_configuration(self):
		self.rows = [row(tokens_in=5)]
		self.limit(monthly_messages=1, monthly_tokens=1000)
		self.assert_quota_exceeded(1)
		self.limit(monthly_messages=10, monthly_tokens=1000)
		self.quota.reserve(1)

	def test_inactive_app_state_denies_ai_use_before_counting(self):
		for state, value in (
			("installed", False),
			("subscribed", False),
			("enabled", False),
			("suspended", True),
			("read_only", True),
		):
			with self.subTest(state=state):
				self.plan = {"plan": "team", "state": {**ACTIVE, state: value}}
				with self.assertRaises(PermissionDeniedError):
					self.quota.reserve(1)
		self.usage.assert_not_called()

	def test_plan_without_a_valid_quota_denies_ai_use(self):
		self.plan = {"plan": "empty", "state": dict(ACTIVE)}
		with self.assertRaises(PermissionDeniedError) as denied:
			self.quota.reserve(1)
		self.assertEqual(str(denied.exception), "The plan of this site does not include AI use.")
		self.plan = {"plan": "team", "state": dict(ACTIVE)}
		for broken in (
			{"monthly_messages": 3},
			{"monthly_messages": True, "monthly_tokens": 100},
			{"monthly_messages": 3, "monthly_tokens": -1},
			{"monthly_messages": "3", "monthly_tokens": 100},
			{"monthly_messages": 3.0, "monthly_tokens": 100},
		):
			with self.subTest(limits=broken):
				self.limit(**broken)
				with self.assertRaises(PermissionDeniedError):
					self.quota.reserve(1)
		self.config["platform_subscriptions"]["assistant"]["plans"]["team"]["ai_quota"] = [3, 100]
		with self.assertRaises(PermissionDeniedError):
			self.quota.reserve(1)

	def test_unknown_plan_or_broken_settings_deny_ai_use(self):
		self.plan = {"plan": None, "state": dict(ACTIVE)}
		with self.assertRaises(PermissionDeniedError):
			self.quota.reserve(1)
		self.plan = {"plan": "team", "state": dict(ACTIVE)}
		self.config["platform_subscriptions"] = {"assistant": ["not", "a", "mapping"]}
		with self.assertRaises(PermissionDeniedError):
			self.quota.reserve(1)
		self.config["platform_ai_quota_app"] = ["assistant"]
		self.assertTrue(self.quota.applies())
		with self.assertRaises(PermissionDeniedError):
			self.quota.reserve(1)

	def test_status_requires_a_manager_and_reports_the_counter(self):
		self.rows = [row(tokens_in=20, tokens_out=10), row(known=False, reserved=15), row(known=False)]
		result = self.quota.status()
		self.require_user.assert_called_once_with(managers_only=True)
		self.assertEqual(
			result,
			{
				"applies": True,
				"active": True,
				"plan": "team",
				"period_start": "2026-12-01T00:00:00",
				"as_of": "2026-12-22T14:30:05",
				"monthly_messages": 3,
				"monthly_tokens": 100,
				"used_messages": 3,
				"used_tokens": 45,
				"usage_unknown": 1,
				"remaining_messages": 0,
				"remaining_tokens": 55,
				"exceeded": True,
			},
		)

	def test_manager_check_runs_before_any_read(self):
		self.require_user.side_effect = PermissionDeniedError
		with self.assertRaises(PermissionDeniedError):
			self.quota.status()
		self.plan_state.assert_not_called()
		self.usage.assert_not_called()

	def test_status_without_a_quota_and_for_an_inactive_plan(self):
		del self.config["platform_ai_quota_app"]
		self.rows = [row(tokens_in=4, tokens_out=1)]
		result = self.quota.status()
		self.assertEqual(
			(result["applies"], result["active"], result["plan"], result["monthly_tokens"]),
			(False, True, None, None),
		)
		self.assertEqual((result["used_messages"], result["used_tokens"]), (1, 5))
		self.assertEqual((result["remaining_tokens"], result["exceeded"]), (None, False))
		self.config["platform_ai_quota_app"] = "assistant"
		self.plan = {"plan": "team", "state": {**ACTIVE, "suspended": True}}
		result = self.quota.status()
		self.assertEqual((result["applies"], result["active"], result["plan"]), (True, False, "team"))
		self.assertEqual((result["monthly_messages"], result["remaining_messages"]), (None, None))
		self.assertFalse(result["exceeded"])

	def test_remaining_quota_never_goes_below_zero(self):
		self.rows = [row(tokens_in=150)]
		result = self.quota.status()
		self.assertEqual((result["remaining_tokens"], result["remaining_messages"]), (0, 2))
		self.assertTrue(result["exceeded"])


if __name__ == "__main__":
	unittest.main()
