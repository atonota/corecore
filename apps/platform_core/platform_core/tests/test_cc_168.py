# SPDX-License-Identifier: MIT
"""CC-168: an upgraded plan renews the site's capabilities.

Expected behaviour comes from task CC-168:

- CC-168-A, "approved higher plan": Press writes a newer plan event and clears the site cache.
  The new feature opens in the same session, through the same decision the screen reads.
- CC-168-B, "previous version event": a delayed event with an older version arrives later.
  The plan does not go back.

Press is the missing outside service. A local stand-in answers its subscription call, so no
request leaves the test. Each case builds its own site, cache and Press answer, so the two
examples stay apart.
"""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

SOURCE = Path(__file__).resolve().parents[1] / "subscription.py"


class PermissionDeniedError(Exception):
	http_status_code = 403


class PlanSandbox:
	"""One tenant site with its own configuration, cache and Press stand-in."""

	def __init__(self, site: str, press_plan: str):
		self.clock = 1000
		self.entries = {}
		self.press_answer = {"site": site, "document_name": "example", "plan": press_plan, "enabled": 1}
		self.config = {
			"press_subscription_url": "https://press.example.test",
			"sk_example": uuid4().hex,
			"platform_subscriptions": {
				"example": {
					"enabled": True,
					"permission_doctype": "Example Record",
					"doctypes": {"Example Record": "export_report"},
					"plans": {
						"basic": {"features": ["overview"]},
						"pro": {"features": ["overview", "export_report"]},
					},
				}
			},
		}
		self.press = Mock(
			return_value=SimpleNamespace(status_code=200, json=lambda: {"message": dict(self.press_answer)})
		)
		self.frappe = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=site, response_headers={}),
			session=SimpleNamespace(user=f"owner@{site}"),
			flags=SimpleNamespace(),
			cache=SimpleNamespace(
				get_value=self._cache_get,
				set_value=self._cache_set,
				delete_value=lambda key: self.entries.pop(key, None),
			),
			get_installed_apps=Mock(return_value=["example"]),
			PermissionError=PermissionDeniedError,
			has_permission=Mock(return_value=True),
			throw=self._raise,
			_=str,
			whitelist=lambda **options: lambda function: function,
		)
		spec = importlib.util.spec_from_file_location(f"subscription_cc168_{uuid4().hex}", SOURCE)
		self.gate = importlib.util.module_from_spec(spec)
		with patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				# CC-170: the payment notice endpoint is rate limited.
				"frappe.rate_limiter": SimpleNamespace(rate_limit=lambda **options: lambda function: function),
				"requests": SimpleNamespace(post=self.press, RequestException=OSError),
			},
		):
			spec.loader.exec_module(self.gate)
		self.gate.time = lambda: self.clock

	@staticmethod
	def _raise(message, exception):
		raise exception(message)

	def _cache_get(self, key, expires=False, **options):
		entry, expires_at = self.entries.get(key, (None, None))
		return entry if expires_at is None or self.clock < expires_at else None

	def _cache_set(self, key, entry, expires_in_sec=None):
		self.entries[key] = (entry, None if expires_in_sec is None else self.clock + expires_in_sec)

	def press_writes_event(self, plan: str, version: int):
		"""Press records the plan change in site configuration and clears the site cache."""
		self.config["platform_plan_events"] = {"example": {"plan": plan, "version": version}}
		self.gate.subscription_update_hook()

	def screen_decision(self):
		"""The decision the signed-in screen reads, for the session that is already open."""
		return self.gate.feature_decision("example", "export_report")

	def save_record(self):
		self.gate.guard_document(SimpleNamespace(doctype="Example Record"))


class TestCC168PlanUpgradeRenewsCapabilities(unittest.TestCase):
	def test_cc_168_a_approved_higher_plan_opens_feature_in_same_session(self):
		sandbox = PlanSandbox("cc168-ust-paket.example.test", press_plan="basic")
		self.assertFalse(sandbox.screen_decision()["allowed"])
		with self.assertRaises(PermissionDeniedError):
			sandbox.save_record()
		session_user = sandbox.frappe.session.user

		# Press approved the upgrade. Its subscription answer may still show the old plan for a while.
		sandbox.press_writes_event("pro", 1)

		decision = sandbox.screen_decision()
		self.assertEqual(sandbox.frappe.session.user, session_user)
		self.assertTrue(decision["allowed"])
		self.assertEqual(decision["plan"], "pro")
		self.assertTrue(decision["state"]["subscribed"])
		sandbox.save_record()
		self.assertEqual(sandbox.gate.applied_plan_version("example"), 1)
		self.assertEqual(sandbox.press.call_count, 1)

	def test_cc_168_b_previous_version_event_does_not_roll_plan_back(self):
		sandbox = PlanSandbox("cc168-onceki-surum.example.test", press_plan="pro")
		sandbox.press_writes_event("pro", 2)
		self.assertTrue(sandbox.screen_decision()["allowed"])

		# The older event about the basic plan arrives late.
		sandbox.press_writes_event("basic", 1)

		decision = sandbox.screen_decision()
		self.assertTrue(decision["allowed"])
		self.assertEqual(decision["plan"], "pro")
		sandbox.save_record()
		self.assertEqual(sandbox.gate.applied_plan_version("example"), 2)
		self.assertFalse(sandbox.gate.apply_plan_event("example", {"plan": "basic", "version": 2}))

		# When the snapshot expires, Press is read again and still confirms the newer plan.
		sandbox.clock += sandbox.gate.CACHE_SECONDS
		self.assertEqual(sandbox.screen_decision()["plan"], "pro")

	def test_invalid_or_unknown_events_change_nothing(self):
		sandbox = PlanSandbox("cc168-gecersiz.example.test", press_plan="basic")
		for event in (
			None,
			"pro",
			{"plan": "pro"},
			{"plan": "", "version": 3},
			{"plan": "pro", "version": 0},
			{"plan": "pro", "version": True},
			{"plan": "pro", "version": "3"},
		):
			with self.subTest(event=event):
				self.assertFalse(sandbox.gate.apply_plan_event("example", event))
		self.assertFalse(sandbox.gate.apply_plan_event("unmanaged", {"plan": "pro", "version": 1}))
		self.assertIsNone(sandbox.gate.applied_plan_version("example"))
		self.assertFalse(sandbox.screen_decision()["allowed"])

	def test_newer_event_after_upgrade_can_still_change_plan(self):
		sandbox = PlanSandbox("cc168-yeni-olay.example.test", press_plan="pro")
		sandbox.press_writes_event("pro", 4)
		sandbox.press_answer["plan"] = "basic"
		sandbox.press_writes_event("basic", 5)
		self.assertEqual(sandbox.screen_decision()["plan"], "basic")
		self.assertFalse(sandbox.screen_decision()["allowed"])


if __name__ == "__main__":
	unittest.main()
