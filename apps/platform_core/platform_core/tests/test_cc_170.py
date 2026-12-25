# SPDX-License-Identifier: MIT
"""CC-170: the source of a payment notice is checked before the subscription changes.

Expected behaviour comes from task CC-170:

- CC-170-A: a valid trial notice reaches the site. Press, the provider, confirms the plan through
  its own subscription method. The subscription apply_event gets exactly one verified event.
- CC-170-B: a notice that Press does not confirm reaches the site. The plan state does not change.

Both cases call `payment_notice`, the address the provider calls. Press is a local stand-in: it
answers like `press.api.developer.marketplace.get_subscription_info` and never uses the network.
Each case has its own site, Press key, cache and module copy, so the two cases share nothing.
"""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

SOURCE = Path(__file__).resolve().parents[1] / "subscription.py"
PRESS_URL = "https://press.example.test"
PRESS_METHOD = "/api/method/press.api.developer.marketplace.get_subscription_info"


class PermissionDeniedError(Exception):
	http_status_code = 403


class LocalPress:
	"""Local stand-in for Press. It knows one site, one app key and the current plan."""

	def __init__(self, site: str, app: str, key: str, plan: str):
		self.site = site
		self.app = app
		self.key = key
		self.plan = plan
		self.enabled = 1
		self.reachable = True
		self.calls: list[dict] = []

	def post(self, url, json, timeout, allow_redirects):
		self.calls.append({"url": url, "json": json})
		if not self.reachable:
			raise OSError("Press is not reachable.")
		if url != PRESS_URL + PRESS_METHOD or json != {"secret_key": self.key}:
			return SimpleNamespace(status_code=401, json=dict)
		answer = {"site": self.site, "document_name": self.app, "plan": self.plan, "enabled": self.enabled}
		return SimpleNamespace(status_code=200, json=lambda: {"message": answer})


class PaymentNoticeSandbox:
	"""One isolated trial area: a site, its Press stand-in, its cache and its own module copy."""

	def __init__(self, site: str):
		self.clock = 1000
		self.entries: dict = {}
		key = uuid4().hex
		self.press = LocalPress(site, "example", key, plan="pro")
		self.frappe = SimpleNamespace(
			conf={
				"press_subscription_url": PRESS_URL,
				"sk_example": key,
				"platform_subscriptions": {
					"example": {
						"enabled": True,
						"permission_doctype": "Example Record",
						"trial_plan": "pro",
						"trial_ends_at": 5000,
						"plans": {
							"pro": {"features": ["export_report"]},
							"basic": {"features": ["overview"], "read_only": True},
						},
					}
				},
			},
			local=SimpleNamespace(site=site, response_headers={}),
			session=SimpleNamespace(user="Guest"),
			cache=SimpleNamespace(
				get_value=self.cache_get, set_value=self.cache_set, delete_value=self.entries.pop
			),
			get_installed_apps=Mock(return_value=["example"]),
			PermissionError=PermissionDeniedError,
			has_permission=Mock(return_value=True),
			_=str,
			whitelist=lambda **options: lambda function: function,
		)
		self.rate_limiter = SimpleNamespace(rate_limit=lambda **options: lambda function: function)
		spec = importlib.util.spec_from_file_location(f"subscription_{uuid4().hex}", SOURCE)
		self.gate = importlib.util.module_from_spec(spec)
		with patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				"frappe.rate_limiter": self.rate_limiter,
				"requests": SimpleNamespace(post=self.press.post, RequestException=OSError),
			},
		):
			spec.loader.exec_module(self.gate)
		self.gate.time = lambda: self.clock

	def cache_get(self, key, **options):
		snapshot, expires = self.entries.get(key, (None, 0))
		return snapshot if self.clock < expires else None

	def cache_set(self, key, snapshot, expires_in_sec=None):
		self.entries[key] = (snapshot, self.clock + (expires_in_sec or 10000))

	def plan(self) -> dict:
		return self.gate.plan_state("example")


class TestCC170PaymentNoticeSource(unittest.TestCase):
	def test_cc_170_a_valid_trial_notice_passes_one_verified_event(self):
		sandbox = PaymentNoticeSandbox("cc170-gecerli.example.test")
		gate = sandbox.gate
		self.assertEqual(sandbox.plan()["plan"], "pro")
		# The trial plan changes at Press. The site still uses its cached plan.
		sandbox.press.plan = "basic"
		self.assertEqual(sandbox.plan()["plan"], "pro")
		calls_before = len(sandbox.press.calls)

		apply_event = Mock(wraps=gate.apply_subscription_event)
		with patch.object(gate, "apply_subscription_event", apply_event):
			answer = gate.payment_notice(app="example", plan="basic", enabled=1)

		self.assertEqual(answer, {"accepted": True})
		apply_event.assert_called_once_with(gate.SubscriptionEvent(app="example", plan="basic", enabled=True))
		# Press was asked once, with the site's own app key, before the event passed on.
		self.assertEqual(len(sandbox.press.calls), calls_before + 1)
		self.assertEqual(sandbox.press.calls[-1]["json"], {"secret_key": sandbox.press.key})
		# The subscription now uses the verified plan.
		state = sandbox.plan()
		self.assertEqual(state["plan"], "basic")
		self.assertTrue(state["state"]["read_only"])

	def test_cc_170_b_unverified_notice_leaves_the_plan_unchanged(self):
		sandbox = PaymentNoticeSandbox("cc170-dogrulanmayan.example.test")
		gate = sandbox.gate
		before = sandbox.plan()
		self.assertEqual(before["plan"], "pro")

		forged = (
			# Press still reports "pro". The notice claims another plan.
			{"app": "example", "plan": "basic", "enabled": 1},
			# Press still reports an enabled subscription. The notice claims it ended.
			{"app": "example", "plan": "pro", "enabled": 0},
			# The site does not manage this app. Its key is never sent anywhere.
			{"app": "other", "plan": "pro", "enabled": 1},
			# The notice body is not a valid notice.
			{"app": "example", "plan": "", "enabled": 1},
			{"app": "example", "plan": "pro", "enabled": "yes"},
			{"app": None, "plan": None, "enabled": None},
		)
		apply_event = Mock(wraps=gate.apply_subscription_event)
		with patch.object(gate, "apply_subscription_event", apply_event):
			for notice in forged:
				with self.subTest(notice=notice), self.assertRaises(gate.PaymentNoticeRejected) as rejected:
					gate.payment_notice(**notice)
				self.assertEqual(rejected.exception.http_status_code, 401)
			# Press cannot be reached, so nothing confirms the notice.
			sandbox.press.reachable = False
			with self.assertRaises(gate.PaymentNoticeRejected):
				gate.payment_notice(app="example", plan="basic", enabled=1)

		apply_event.assert_not_called()
		sandbox.press.reachable = True
		sandbox.press.plan = "basic"
		# The cached plan is the one from before the notices. Nothing was invalidated.
		self.assertEqual(sandbox.plan(), before)
		self.assertEqual(
			[call["json"] for call in sandbox.press.calls],
			[{"secret_key": sandbox.press.key}] * len(sandbox.press.calls),
		)


if __name__ == "__main__":
	unittest.main()
