# SPDX-License-Identifier: MIT
"""A new site gets the one free plan when it opens (CC-165).

The tests call the hook that site installation runs, then read the result through the
same feature gate that server actions use. Each case builds its own site configuration,
so the site without a plan and the site with a paid subscription never share state.
"""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

HOOKS = Path(__file__).resolve().parents[1] / "hooks.py"
SOURCE = Path(__file__).resolve().parents[1] / "subscription.py"


class PermissionDeniedError(Exception):
	http_status_code = 403


class SiteSandbox:
	"""One isolated site: its own configuration, cache and Press answer."""

	def __init__(self, site: str, config: dict, press_plan: str | None = None):
		self.entries = {}
		self.writes = []
		self.config = config
		self.frappe = SimpleNamespace(
			conf=config,
			local=SimpleNamespace(site=site, response_headers={}),
			session=SimpleNamespace(user="owner@example.test"),
			cache=SimpleNamespace(
				get_value=lambda key, **options: self.entries.get(key),
				set_value=lambda key, snapshot, **options: self.entries.__setitem__(key, snapshot),
				delete_value=lambda key: self.entries.pop(key, None),
			),
			get_installed_apps=Mock(return_value=["frappe", "platform_core", "example"]),
			PermissionError=PermissionDeniedError,
			has_permission=Mock(return_value=True),
			_=str,
			whitelist=lambda **options: lambda function: function,
		)
		self.installer = SimpleNamespace(update_site_config=self.update_site_config)
		response = {"site": site, "document_name": "example", "plan": press_plan, "enabled": 1}
		self.post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"message": response}))
		spec = importlib.util.spec_from_file_location(f"subscription_{site}", SOURCE)
		self.gate = importlib.util.module_from_spec(spec)
		with self.modules():
			spec.loader.exec_module(self.gate)

	def modules(self):
		return patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				"frappe.installer": self.installer,
				# CC-170: the payment notice endpoint is rate limited.
				"frappe.rate_limiter": SimpleNamespace(rate_limit=lambda **options: lambda function: function),
				"requests": SimpleNamespace(post=self.post, RequestException=OSError),
			},
		)

	def update_site_config(self, key, setting, validate=True):
		# The real call writes site_config.json; the sandbox keeps the file in memory.
		self.writes.append((key, setting))
		self.config[key] = setting

	def open_site(self):
		with self.modules():
			self.gate.assign_free_plan()


def example_settings() -> dict:
	return {
		"enabled": True,
		"permission_doctype": "Example Record",
		"free_plan": "free",
		"plans": {
			"free": {"features": ["overview"]},
			"pro": {"features": ["overview", "export_report"]},
		},
	}


class FreePlanOnSiteOpenTest(unittest.TestCase):
	def test_cc_165_a_site_without_plan_gets_the_one_free_plan(self):
		site = SiteSandbox(
			"no-plan.example.test", {"platform_subscriptions": {"example": example_settings()}}
		)
		with site.modules():
			self.assertFalse(site.gate.has_feature("example", "overview"))

		site.open_site()

		with site.modules():
			state = site.gate.plan_state("example")
			self.assertEqual(state["plan"], "free")
			self.assertTrue(state["state"]["subscribed"])
			self.assertTrue(site.gate.has_feature("example", "overview"))
			self.assertFalse(site.gate.has_feature("example", "export_report"))
		self.assertEqual(site.writes, [("platform_plan_assignments", {"example": "free"})])

		# A second run keeps the one assignment and writes nothing.
		site.open_site()
		self.assertEqual(len(site.writes), 1)

	def test_cc_165_b_paid_subscription_is_not_overwritten(self):
		config = {
			"press_subscription_url": "https://press.example.test",
			"sk_example": "press-key-for-test",
			"platform_subscriptions": {"example": example_settings()},
		}
		site = SiteSandbox("paid.example.test", config, press_plan="pro")

		site.open_site()

		self.assertEqual(site.writes, [])
		self.assertNotIn("platform_plan_assignments", config)
		with site.modules():
			self.assertEqual(site.gate.plan_state("example")["plan"], "pro")
			self.assertTrue(site.gate.has_feature("example", "export_report"))

	def test_existing_local_assignment_is_kept(self):
		config = {
			"platform_subscriptions": {"example": example_settings()},
			"platform_plan_assignments": {"example": "pro"},
		}
		site = SiteSandbox("assigned.example.test", config)

		site.open_site()

		self.assertEqual(site.writes, [])
		with site.modules():
			self.assertEqual(site.gate.plan_state("example")["plan"], "pro")

	def test_undefined_free_plan_is_not_assigned(self):
		settings = example_settings()
		settings["free_plan"] = "missing"
		site = SiteSandbox("broken.example.test", {"platform_subscriptions": {"example": settings}})

		site.open_site()

		self.assertEqual(site.writes, [])
		with site.modules():
			self.assertIsNone(site.gate.plan_state("example")["plan"])

	def test_site_install_runs_the_assignment(self):
		source = HOOKS.read_text(encoding="utf-8")
		after_install = source.split("after_install = [", 1)[1].split("]", 1)[0]
		self.assertIn('"platform_core.subscription.assign_free_plan"', after_install)


if __name__ == "__main__":
	unittest.main()
