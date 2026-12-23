# SPDX-License-Identifier: MIT
"""CC-57: module settings stay apart.

Each test builds its own site: its own site config, its own installed apps and its own module code.
"Two modules with the same color key" and "the read of an undefined module" share nothing.
The module code is a real function whose globals carry the module's package name, as Frappe loads it.
"""

from contextlib import ExitStack
from inspect import unwrap
from types import FunctionType, SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import call, set_module_setting
from platform_core.shell import app_modules

SITE = "alfa.example"
SETTINGS_KEY = "app_module_settings"


def _theme():
	"""Body of each fake module's "theme" action. It reads the color through the core."""
	return {"color": module_settings().get("color")}  # noqa: F821 - bound per module below


class _Site:
	"""One isolated site. Each module's settings declaration comes from its own hooks."""

	def __init__(self, declarations: dict[str, dict]):
		self.declarations = declarations
		self.modules = tuple(declarations)
		self.config: dict = {}
		self.functions = {}
		for app in self.modules:
			function = self.module_function(app)
			self.functions[f"{app}.api.theme"] = function
		self.allowed_methods = dict.fromkeys(self.functions.values(), ["POST"])

	@staticmethod
	def module_function(app: str):
		"""Return the theme action as module `app` would define it in `app/api.py`."""
		namespace = {
			"__name__": f"{app}.api",
			"__builtins__": __builtins__,
			"module_settings": app_modules.module_settings,
		}
		function = FunctionType(_theme.__code__, namespace, "theme")
		function.__module__ = f"{app}.api"
		return function

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "override_whitelisted_methods":
			return {}
		if hook == "app_module_actions":
			return {"theme": [f"{app_name}.api.theme"]} if app_name in self.modules else {}
		if hook == "app_module_settings":
			# Frappe turns each dict value into a list. Without app_name it merges every app.
			apps = [app_name] if app_name else list(self.modules)
			merged: dict = {}
			for app in apps:
				for name, default in self.declarations.get(app, {}).items():
					merged.setdefault(name, []).append(default)
			return merged
		return {}

	def update_site_config(self, key, new_value, validate=True):
		self.config[key] = new_value

	def enter(self, stack: ExitStack) -> None:
		stack.enter_context(patch("platform_core.api.app_modules.require_session"))
		stack.enter_context(patch("platform_core.api.app_modules.frappe.only_for"))
		stack.enter_context(patch.object(frappe.local, "site", SITE))
		stack.enter_context(patch.object(frappe.local, "conf", frappe._dict(self.config)))
		stack.enter_context(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		stack.enter_context(patch.object(frappe.local, "session", frappe._dict(user="admin@example.com")))
		stack.enter_context(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", self.allowed_methods))
		stack.enter_context(
			patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True)
		)
		stack.enter_context(patch.object(frappe, "whitelisted", list(self.functions.values())))
		stack.enter_context(
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps",
				return_value=["frappe", "platform_core", *self.modules],
			)
		)
		stack.enter_context(patch("platform_core.shell.app_modules._", lambda message, **kwargs: message))
		stack.enter_context(patch("platform_core.api.app_modules._", lambda message, **kwargs: message))
		stack.enter_context(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks))
		stack.enter_context(
			patch("platform_core.shell.app_modules.frappe.get_attr", side_effect=self.functions.__getitem__)
		)
		stack.enter_context(
			patch(
				"platform_core.shell.app_modules.frappe.get_site_config",
				side_effect=lambda **kwargs: frappe._dict(self.config),
			)
		)
		stack.enter_context(
			patch("platform_core.shell.app_modules.update_site_config", side_effect=self.update_site_config)
		)
		stack.enter_context(patch("platform_core.shell.app_modules.is_system_user", return_value=True))

	def request(self, function, **kwargs):
		"""One HTTP request. The site config is read again, as Frappe does for each request."""
		with ExitStack() as stack:
			self.enter(stack)
			return unwrap(function)(**kwargs)

	def theme(self, module: str) -> dict:
		return self.request(call, module=module, action="theme")


class TestTwoModulesSameColorKey(TestCase):
	"""CC-57-A: "belge" and "etiket" both declare a "color" setting."""

	def setUp(self):
		self.site = _Site({"belge": {"color": "#111111"}, "etiket": {"color": "#222222"}})

	def test_cc_57_a_each_module_gets_its_own_color(self):
		"""CC-57-A: each module reads its own default and later its own stored color."""
		self.assertEqual(self.site.theme("belge"), {"color": "#111111"})
		self.assertEqual(self.site.theme("etiket"), {"color": "#222222"})

		self.assertEqual(
			self.site.request(set_module_setting, module="belge", key="color", setting_value="#aa0000"),
			{"module": "belge", "key": "color", "value": "#aa0000"},
		)
		self.site.request(set_module_setting, module="etiket", key="color", setting_value="#0000aa")

		# The stored key carries the site and the module name.
		self.assertEqual(
			self.site.config[SETTINGS_KEY],
			{f"{SITE}:belge:color": "#aa0000", f"{SITE}:etiket:color": "#0000aa"},
		)
		self.assertEqual(self.site.theme("belge"), {"color": "#aa0000"})
		self.assertEqual(self.site.theme("etiket"), {"color": "#0000aa"})

	def test_value_stored_for_another_site_is_not_read(self):
		self.site.config[SETTINGS_KEY] = {"beta.example:belge:color": "#ffffff", "color": "#ffffff"}
		self.assertEqual(self.site.theme("belge"), {"color": "#111111"})

	def test_change_of_one_module_keeps_the_other(self):
		self.site.request(set_module_setting, module="belge", key="color", setting_value="#aa0000")
		self.site.request(set_module_setting, module="belge", key="color", setting_value="#bb0000")
		self.assertEqual(self.site.theme("belge"), {"color": "#bb0000"})
		self.assertEqual(self.site.theme("etiket"), {"color": "#222222"})


class TestUndefinedModuleRead(TestCase):
	"""CC-57-B: "notlar" declares no color. "belge" declares one."""

	def setUp(self):
		self.site = _Site({"belge": {"color": "#111111"}, "notlar": {}})

	def test_cc_57_b_undefined_module_gets_no_other_default(self):
		"""CC-57-B: the read of "notlar" returns no value, not the default of "belge"."""
		self.assertEqual(self.site.theme("notlar"), {"color": None})
		self.site.request(set_module_setting, module="belge", key="color", setting_value="#aa0000")
		self.assertEqual(self.site.theme("notlar"), {"color": None})
		self.assertEqual(self.site.theme("belge"), {"color": "#aa0000"})

	def test_undefined_module_cannot_store_a_foreign_key(self):
		with self.assertRaises(frappe.ValidationError):
			self.site.request(set_module_setting, module="notlar", key="color", setting_value="#aa0000")
		self.assertEqual(self.site.config, {})

	def test_code_outside_installed_modules_cannot_read(self):
		stray = _Site.module_function("yok")
		with ExitStack() as stack, self.assertRaises(frappe.PermissionError):
			self.site.enter(stack)
			stray()

	def test_closed_module_cannot_read(self):
		self.site.config["closed_app_modules"] = ["belge"]
		with ExitStack() as stack, self.assertRaises(frappe.PermissionError):
			self.site.enter(stack)
			self.site.functions["belge.api.theme"]()

	def test_unknown_or_core_module_cannot_be_configured(self):
		for module in ("yok", "frappe", "platform_core"):
			with self.subTest(module=module), self.assertRaises(frappe.PermissionError):
				self.site.request(set_module_setting, module=module, key="color", setting_value="#aa0000")
		self.assertEqual(self.site.config, {})

	def test_value_must_be_a_short_plain_value(self):
		for bad_value in ({"a": 1}, ["x"], "x" * 141, float("nan"), float("inf")):
			with self.subTest(bad_value=bad_value), self.assertRaises(frappe.ValidationError):
				self.site.request(set_module_setting, module="belge", key="color", setting_value=bad_value)
		self.assertEqual(self.site.config, {})

	def test_endpoint_registration(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[set_module_setting], ["POST"])
