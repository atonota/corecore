# SPDX-License-Identifier: MIT
"""CC-P271: a module opens only in the markets its declaration allows.

A module declares `allowed_markets` and `blocked_markets` in its `app_module_markets` hook.
The core reads the tenant's billing country and market before it opens the module.

Each test builds its own trial site ("cc-p271"): its own site config, its own tenant defaults and
its own installed modules. The "bordro" module lives only in this test. It is allowed only in TR.
"etiket" declares no rule. "kargo" is blocked in DE. The core gets no business model.
The tests call the product's HTTP entry points: `set_module_state`, `get_manifest` and
`preview_market_closures`.
"""

from contextlib import ExitStack, nullcontext
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import get_manifest, preview_market_closures, set_module_state
from platform_core.market_gate import ModuleMarketError, open_markets

CLOSED_KEY = "closed_app_modules"
MODULES = ("bordro", "etiket", "kargo")
MARKET_RULES = {
	"bordro": {"allowed_markets": ["TR"]},
	"kargo": {"blocked_markets": ["DE"]},
}


class _Database:
	"""Tenant defaults of one trial site. A write would fail the test."""

	def __init__(self, defaults: dict):
		self.defaults = defaults

	def get_default(self, key, parent="__default"):
		if parent != "__default":
			return None
		return self.defaults.get(key)

	def __getattr__(self, name):
		raise AssertionError(f"The market rule must not call frappe.db.{name}.")


class _Site:
	"""One isolated trial site named cc-p271."""

	def __init__(self, billing_country=None, market=None, closed=(), roles=("System Manager",)):
		self.config: dict = {CLOSED_KEY: list(closed)} if closed else {}
		defaults = {}
		if billing_country:
			defaults["billing_country"] = billing_country
		if market:
			defaults["market"] = market
		self.db = _Database(defaults)
		self.roles = list(roles)
		self.config_writes: list = []

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_markets":
			return {key: list(codes) for key, codes in MARKET_RULES.get(app_name, {}).items()}
		return {} if hook != "app_module_screens" and hook != "app_module_help_topics" else []

	def update_site_config(self, key, new_value, validate=True):
		self.config_writes.append(key)
		self.config[key] = new_value

	def only_for(self, roles, message=False):
		roles = [roles] if isinstance(roles, str) else roles
		if not set(roles) & set(self.roles):
			raise frappe.PermissionError

	def request(self, function, **kwargs):
		"""One HTTP request on this site. The site config and defaults are read again."""
		with ExitStack() as stack:
			stack.enter_context(patch("platform_core.api.app_modules.require_session"))
			stack.enter_context(
				patch("platform_core.api.app_modules.frappe.only_for", side_effect=self.only_for)
			)
			stack.enter_context(patch.object(frappe.local, "conf", frappe._dict(self.config)))
			stack.enter_context(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
			stack.enter_context(patch.object(frappe.local, "site", "cc-p271"))
			stack.enter_context(patch("platform_core.market_gate.frappe.db", self.db))
			stack.enter_context(patch.object(frappe.local, "response", frappe._dict()))
			stack.enter_context(patch.object(frappe.local, "response_headers", {}))
			stack.enter_context(patch.object(frappe.local, "session", frappe._dict(user="owner@example.com")))
			stack.enter_context(
				patch(
					"platform_core.shell.app_modules.frappe.get_installed_apps",
					return_value=["frappe", "platform_core", *MODULES],
				)
			)
			stack.enter_context(
				patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks)
			)
			stack.enter_context(patch("platform_core.market_gate.frappe.get_hooks", side_effect=self.hooks))
			stack.enter_context(patch("platform_core.market_gate._", lambda message, **kwargs: message))
			stack.enter_context(patch("platform_core.shell.app_modules._", lambda message, **kwargs: message))
			stack.enter_context(patch("platform_core.api.app_modules.app_tool_references", return_value={}))
			stack.enter_context(
				patch(
					"platform_core.shell.app_modules.frappe.get_site_config",
					side_effect=lambda **kwargs: frappe._dict(self.config),
				)
			)
			stack.enter_context(
				patch(
					"platform_core.shell.app_modules.update_site_config", side_effect=self.update_site_config
				)
			)
			# The site file lock needs a bench folder. The test site keeps its config in memory.
			stack.enter_context(patch("platform_core.shell.app_modules.filelock", lambda name: nullcontext()))
			self.response = frappe.local.response
			return unwrap(function)(**kwargs)


class TestModuleMarketRule(TestCase):
	def test_cc_p271_a_tr_only_module_is_refused_for_a_de_tenant(self):
		"""CC-P271-A: the module is open only in TR. The tenant bills in DE. The request is refused."""
		site = _Site(billing_country="DE", closed=["bordro"])

		with self.assertRaises(ModuleMarketError) as refused:
			site.request(set_module_state, module="bordro", enabled=True)

		self.assertEqual(refused.exception.http_status_code, 422)
		self.assertEqual(
			site.response["module_market_error"],
			{
				"code": "ModuleMarketError",
				"module": "bordro",
				"reason": "market_not_allowed",
				"billing_country": "DE",
				"market": None,
				"allowed_markets": ["TR"],
				"blocked_markets": [],
			},
		)
		self.assertEqual(site.config[CLOSED_KEY], ["bordro"])
		self.assertEqual(site.config_writes, [])
		# The opening data tells why the module is missing.
		manifest = site.request(get_manifest)
		self.assertNotIn("bordro", [app["name"] for app in manifest["apps"]])
		self.assertEqual(manifest["closed_apps"], [{"name": "bordro", "reason": "market_not_allowed"}])

	def test_cc_p271_b_tr_tenant_opens_the_same_module(self):
		"""CC-P271-B: the tenant bills in TR. The same module opens."""
		site = _Site(billing_country="TR", closed=["bordro"])

		self.assertEqual(
			site.request(set_module_state, module="bordro", enabled=True),
			{"module": "bordro", "enabled": True},
		)

		self.assertEqual(site.config[CLOSED_KEY], [])
		manifest = site.request(get_manifest)
		self.assertIn("bordro", [app["name"] for app in manifest["apps"]])
		self.assertEqual(manifest["closed_apps"], [])

	def test_cc_p271_c_module_without_rule_opens_in_every_market(self):
		"""CC-P271-C: a module without a rule opens for a DE, a TR and an unknown tenant."""
		for billing_country in ("DE", "TR", "US", None):
			with self.subTest(billing_country=billing_country):
				site = _Site(billing_country=billing_country, closed=["etiket"])
				self.assertEqual(
					site.request(set_module_state, module="etiket", enabled=True),
					{"module": "etiket", "enabled": True},
				)
				self.assertEqual(site.config[CLOSED_KEY], [])

	def test_tenant_market_outside_the_allowed_list_is_refused(self):
		"""The billing country is TR, but the tenant market is DE. Both codes must be allowed."""
		site = _Site(billing_country="TR", market="DE", closed=["bordro"])
		with self.assertRaises(ModuleMarketError):
			site.request(set_module_state, module="bordro", enabled=True)
		self.assertEqual(site.response["module_market_error"]["market"], "DE")
		self.assertEqual(site.config[CLOSED_KEY], ["bordro"])

	def test_tenant_without_billing_country_or_market_cannot_open_a_limited_module(self):
		site = _Site(closed=["bordro"])
		with self.assertRaises(ModuleMarketError):
			site.request(set_module_state, module="bordro", enabled=True)
		self.assertEqual(site.response["module_market_error"]["reason"], "market_unknown")
		self.assertEqual(
			site.request(get_manifest)["closed_apps"], [{"name": "bordro", "reason": "market_unknown"}]
		)

	def test_blocked_market_is_refused_and_other_markets_open(self):
		blocked = _Site(billing_country="DE", closed=["kargo"])
		with self.assertRaises(ModuleMarketError):
			blocked.request(set_module_state, module="kargo", enabled=True)
		self.assertEqual(blocked.response["module_market_error"]["reason"], "market_blocked")

		allowed = _Site(billing_country="FR", closed=["kargo"])
		self.assertEqual(
			allowed.request(set_module_state, module="kargo", enabled=True),
			{"module": "kargo", "enabled": True},
		)

	def test_closing_is_never_refused_by_the_market_rule(self):
		site = _Site(billing_country="DE")
		self.assertEqual(
			site.request(set_module_state, module="bordro", enabled=False),
			{"module": "bordro", "enabled": False},
		)
		self.assertEqual(site.config[CLOSED_KEY], ["bordro"])

	def test_module_closed_by_the_owner_shows_its_own_reason(self):
		site = _Site(billing_country="TR", closed=["etiket"])
		self.assertEqual(
			site.request(get_manifest)["closed_apps"], [{"name": "etiket", "reason": "closed_by_site"}]
		)

	def test_open_module_outside_the_rule_appears_in_the_closure_preview(self):
		"""The tenant moved to DE after bordro and kargo were opened. The preview lists both. Nothing closes."""
		site = _Site(billing_country="DE")

		preview = site.request(preview_market_closures)

		self.assertEqual(
			preview,
			{
				"read_only": True,
				"billing_country": "DE",
				"market": None,
				"modules": [
					{
						"module": "bordro",
						"reason": "market_not_allowed",
						"allowed_markets": ["TR"],
						"blocked_markets": [],
					},
					{
						"module": "kargo",
						"reason": "market_blocked",
						"allowed_markets": [],
						"blocked_markets": ["DE"],
					},
				],
			},
		)
		self.assertEqual(site.config_writes, [])
		self.assertNotIn(CLOSED_KEY, site.config)

	def test_closure_preview_skips_closed_modules_and_allowed_tenants(self):
		self.assertEqual(_Site(billing_country="TR").request(preview_market_closures)["modules"], [])
		closed = _Site(billing_country="DE", closed=["bordro", "kargo"])
		self.assertEqual(closed.request(preview_market_closures)["modules"], [])

	def test_closure_preview_is_for_the_system_manager_only(self):
		site = _Site(billing_country="DE", roles=("Employee",))
		with self.assertRaises(frappe.PermissionError):
			site.request(preview_market_closures)

	def test_open_markets_setting_is_not_changed(self):
		before = open_markets()
		_Site(billing_country="TR", closed=["bordro"]).request(
			set_module_state, module="bordro", enabled=True
		)
		self.assertEqual(open_markets(), before)
