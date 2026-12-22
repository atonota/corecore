# SPDX-License-Identifier: MIT
"""G-92: the gateway applies the plan quota under a site lock, before it writes the usage record."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from platform_core.model_gateway import gateway, ledger, plan_quota


class PlanQuotaGateTests(unittest.TestCase):
	def setUp(self):
		self.account = SimpleNamespace(name="original", enabled=1, has_monthly_budget=0)
		self.api = SimpleNamespace(name="fixture", account="original", modified="initial", enabled=1)
		self.model = SimpleNamespace(context_size=128, prices_known=0)
		self.target = SimpleNamespace(account=self.account, api=self.api, model=self.model, provider=Mock())
		self.request = gateway.policy.Request([{"role": "user", "content": "test"}], [], None, 12)

	def reserve(self, *, applies, check):
		with (
			patch.object(gateway.frappe, "db", Mock()),
			patch.object(gateway.frappe, "session", SimpleNamespace(user="fixture")),
			patch.object(gateway, "scoped_lock") as lock,
			patch.object(
				gateway, "lock_row", side_effect=[self.account, self.api, SimpleNamespace(enabled=1)]
			),
			patch.object(ledger, "price", return_value=None),
			patch.object(ledger, "remaining", return_value=None),
			patch.object(ledger, "api_quota", return_value=True),
			patch.object(ledger, "site_quota", return_value=True),
			patch.object(plan_quota, "applies", return_value=applies),
			patch.object(plan_quota, "reserve", side_effect=check) as quota,
			patch.object(ledger, "begin", return_value="fixture-log") as begin,
		):
			try:
				outcome = gateway._reserve(None, self.target, self.request)
			except gateway.Denied as failure:
				outcome = failure
		return outcome, lock, quota, begin

	def test_spent_plan_quota_writes_no_usage_record(self):
		outcome, lock, quota, begin = self.reserve(applies=True, check=gateway.Denied(429, "quota_exceeded"))
		self.assertEqual((outcome.status, outcome.code), (429, "quota_exceeded"))
		quota.assert_called_once_with(gateway.input_token_bound(self.model, self.request) + 12)
		self.assertIn(call("plan", gateway.frappe.local.site), lock.call_args_list)
		begin.assert_not_called()

	def test_call_within_the_plan_quota_reserves_the_attempt(self):
		outcome, _lock, quota, begin = self.reserve(applies=True, check=None)
		self.assertEqual(outcome, "fixture-log")
		quota.assert_called_once()
		begin.assert_called_once()

	def test_site_without_a_plan_quota_takes_no_site_lock(self):
		outcome, lock, _quota, begin = self.reserve(applies=False, check=None)
		self.assertEqual(outcome, "fixture-log")
		self.assertNotIn("plan", [entry.args[0] for entry in lock.call_args_list])
		begin.assert_called_once()
