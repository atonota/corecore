# SPDX-License-Identifier: MIT
"""CC-174: a new feature opens only for the companies on its rollout list.

Expected behaviour comes from task CC-174:

- CC-174-A: a company in the trial group runs the new behaviour. A company outside the group keeps
  the old behaviour.
- CC-174-B: the feature is switched off at once. The old behaviour runs again on the next call.

Each company has its own Frappe site, so the site name is the company identity. Both cases run
through the product entry points: the whitelisted `feature_decision`, `has_feature` and a server
action wrapped by `rollout`. Each case has its own site, settings and Press stand-in, so the two
cases stay apart. Press is a local stand-in and the test never calls the network.
"""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

SUBSCRIPTION = Path(__file__).resolve().parents[1] / "subscription.py"


class PermissionDeniedError(Exception):
	http_status_code = 403


class RolloutSandbox:
	"""One isolated trial site with its own configuration, cache and Press stand-in."""

	def __init__(self, site: str, rollout: dict):
		key = uuid4().hex
		self.entries = {}
		self.config = {
			"press_subscription_url": "https://press.cc-174.example.invalid",
			"sk_example": key,
			"platform_subscriptions": {
				"example": {
					"enabled": True,
					"permission_doctype": "Example Record",
					"plans": {"pro": {"features": ["new_report"]}},
				}
			},
			"platform_rollouts": {"example": {"new_report": rollout}},
		}
		self.frappe = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=site, response_headers={}),
			session=SimpleNamespace(user="cc174.kullanici@example.test"),
			cache=SimpleNamespace(
				get_value=lambda cache_key, **options: self.entries.get((self.frappe.local.site, cache_key)),
				set_value=lambda cache_key, snapshot, **options: self.entries.__setitem__(
					(self.frappe.local.site, cache_key), snapshot
				),
				delete_value=lambda cache_key: self.entries.pop((self.frappe.local.site, cache_key), None),
			),
			get_installed_apps=Mock(return_value=["example"]),
			PermissionError=PermissionDeniedError,
			has_permission=Mock(return_value=True),
			throw=self._throw,
			_=str,
			whitelist=lambda **options: lambda function: function,
		)
		# Press answers for whichever site asks, like one subscription per company site.
		self.post = Mock(side_effect=self._press_reply)
		spec = importlib.util.spec_from_file_location(f"subscription_cc174_{uuid4().hex}", SUBSCRIPTION)
		self.gate = importlib.util.module_from_spec(spec)
		with patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				# CC-170: the payment notice endpoint is rate limited.
				"frappe.rate_limiter": SimpleNamespace(rate_limit=lambda **options: lambda function: function),
				"requests": SimpleNamespace(post=self.post, RequestException=OSError),
			},
		):
			spec.loader.exec_module(self.gate)
		self.calls = []

		@self.gate.rollout("example", "new_report", fallback=self._old_report)
		def report(company):
			self.calls.append(("new", company))
			return "new report"

		self.report = report

	@staticmethod
	def _throw(message, exception):
		raise exception(message)

	def _press_reply(self, url, json, timeout, allow_redirects):
		message = {
			"site": self.frappe.local.site,
			"document_name": "example",
			"plan": "pro",
			"enabled": 1,
		}
		return SimpleNamespace(status_code=200, json=lambda: {"message": message})

	def _old_report(self, company):
		self.calls.append(("old", company))
		return "old report"

	def as_company(self, site: str):
		self.frappe.local.site = site
		return self


class TestCC174TrialGroupCompany(unittest.TestCase):
	"""CC-174-A: the new behaviour runs only for the companies in the trial group."""

	GROUP_COMPANY = "cc174-deneme-grubu.example.test"
	OTHER_COMPANY = "cc174-grup-disi.example.test"

	def setUp(self):
		self.sandbox = RolloutSandbox(
			self.GROUP_COMPANY, {"enabled": True, "companies": [self.GROUP_COMPANY]}
		)

	def test_company_in_trial_group_runs_new_behaviour(self):
		gate = self.sandbox.gate
		decision = gate.feature_decision("example", "new_report")
		self.assertTrue(decision["allowed"])
		self.assertTrue(decision["rollout"])
		self.assertTrue(gate.has_feature("example", "new_report"))
		self.assertEqual(self.sandbox.report(self.GROUP_COMPANY), "new report")

		self.sandbox.as_company(self.OTHER_COMPANY)
		decision = gate.feature_decision("example", "new_report")
		self.assertFalse(decision["allowed"])
		self.assertFalse(decision["rollout"])
		self.assertEqual(decision["operations"], {"read": False, "write": False, "export": True})
		self.assertFalse(gate.has_feature("example", "new_report", operation="read"))
		self.assertEqual(self.sandbox.report(self.OTHER_COMPANY), "old report")
		self.assertEqual(
			self.sandbox.calls, [("new", self.GROUP_COMPANY), ("old", self.OTHER_COMPANY)]
		)

	def test_feature_without_a_rollout_entry_keeps_its_plan_decision(self):
		del self.sandbox.config["platform_rollouts"]
		self.sandbox.as_company(self.OTHER_COMPANY)
		decision = self.sandbox.gate.feature_decision("example", "new_report")
		self.assertTrue(decision["allowed"])
		self.assertTrue(decision["rollout"])
		self.assertEqual(self.sandbox.report(self.OTHER_COMPANY), "new report")


class TestCC174InstantSwitchOff(unittest.TestCase):
	"""CC-174-B: switching the feature off brings the old behaviour back at once."""

	COMPANY = "cc174-anlik-kapatma.example.test"

	def setUp(self):
		self.sandbox = RolloutSandbox(self.COMPANY, {"enabled": True, "companies": [self.COMPANY]})
		self.rollout = self.sandbox.config["platform_rollouts"]["example"]["new_report"]

	def test_switched_off_feature_uses_old_behaviour_again(self):
		gate = self.sandbox.gate
		self.assertEqual(self.sandbox.report(self.COMPANY), "new report")
		self.assertTrue(gate.has_feature("example", "new_report"))

		# The switch takes effect without clearing the plan cache or waiting for it to expire.
		self.rollout["enabled"] = False
		self.assertEqual(self.sandbox.report(self.COMPANY), "old report")
		decision = gate.feature_decision("example", "new_report")
		self.assertFalse(decision["allowed"])
		self.assertFalse(decision["rollout"])
		self.assertFalse(gate.has_feature("example", "new_report"))
		self.assertEqual(self.sandbox.calls, [("new", self.COMPANY), ("old", self.COMPANY)])
		self.assertEqual(self.sandbox.post.call_count, 1)

	def test_unclear_rollout_settings_fall_back_to_old_behaviour(self):
		for broken in (
			{"companies": [self.COMPANY]},
			{"enabled": "true", "companies": [self.COMPANY]},
			{"enabled": True, "companies": self.COMPANY},
			{"enabled": True, "companies": [None]},
			{"enabled": True},
			[self.COMPANY],
			None,
		):
			with self.subTest(broken=broken):
				self.sandbox.config["platform_rollouts"]["example"]["new_report"] = broken
				self.assertFalse(self.sandbox.gate.has_feature("example", "new_report"))
				self.assertEqual(self.sandbox.report(self.COMPANY), "old report")

	def test_unclear_app_rollout_list_falls_back_to_old_behaviour(self):
		for broken in ("new_report", ["new_report"], None):
			with self.subTest(broken=broken):
				self.sandbox.config["platform_rollouts"] = {"example": broken}
				self.assertFalse(self.sandbox.gate.has_feature("example", "new_report"))
				self.assertEqual(self.sandbox.report(self.COMPANY), "old report")


if __name__ == "__main__":
	unittest.main()
