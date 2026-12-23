# SPDX-License-Identifier: MIT
"""CC-53: a module is closed and opened again without losing its data.

Each test builds its own site: its own site config, its own installed apps and its own module
stores. "Three modules closed and opened again" and "a new record while closed" share nothing.
The module stores stand in for the doctypes each module owns. The core never writes them.
"""

from contextlib import ExitStack
from inspect import unwrap
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core import hooks
from platform_core.api.app_modules import call, set_module_state

MODULES = ("belge", "etiket", "notlar")
CLOSED_KEY = "closed_app_modules"


class _Site:
	"""One isolated test site with three installed modules and a store per module."""

	def __init__(self):
		self.config: dict = {}
		self.stores: dict[str, list[dict]] = {app: [] for app in MODULES}
		self.handler_calls: list[tuple[str, str]] = []

	def module_function(self, app: str, action: str):
		def run(**params):
			self.handler_calls.append((app, action))
			if action == "create":
				record = {"title": params["title"]}
				self.stores[app].append(record)
				return record
			return list(self.stores[app])

		return run

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions" and app_name in MODULES:
			return {
				"create": [f"{app_name}.api.create"],
				"list": [f"{app_name}.api.list_records"],
			}
		return {}

	def get_attr(self, path: str):
		app, _separator, function = path.partition(".api.")
		return self.module_function(app, "create" if function == "create" else "list")

	def update_site_config(self, key, new_value, validate=True):
		if new_value == "None":
			self.config.pop(key, None)
		else:
			self.config[key] = new_value

	def enter(self, stack: ExitStack) -> None:
		stack.enter_context(patch("platform_core.api.app_modules.require_session"))
		stack.enter_context(patch("platform_core.api.app_modules.frappe.only_for"))
		stack.enter_context(patch.object(frappe.local, "conf", frappe._dict(self.config)))
		stack.enter_context(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		stack.enter_context(
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps",
				return_value=["frappe", "platform_core", *MODULES],
			)
		)
		# The translation layer would load the fake modules. The test reads the English message.
		stack.enter_context(patch("platform_core.shell.app_modules._", lambda message, **kwargs: message))
		stack.enter_context(patch("platform_core.api.app_modules._", lambda message, **kwargs: message))
		stack.enter_context(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks))
		stack.enter_context(
			patch("platform_core.shell.app_modules.frappe.get_attr", side_effect=self.get_attr)
		)
		stack.enter_context(
			patch("platform_core.shell.app_modules.update_site_config", side_effect=self.update_site_config)
		)

	def request(self, function, **kwargs):
		"""One HTTP request. The site config is read again, as Frappe does for each request."""
		with ExitStack() as stack:
			self.enter(stack)
			return unwrap(function)(**kwargs)


class TestCloseModuleWithoutDataLoss(TestCase):
	def setUp(self):
		self.site = _Site()

	def test_cc_53_a_three_modules_closed_and_opened_keep_their_records(self):
		"""CC-53-A: three modules with one record each are closed and opened. Three records stay."""
		for app in MODULES:
			self.site.request(call, module=app, action="create", params={"title": f"{app} record"})

		for app in MODULES:
			self.assertEqual(
				self.site.request(set_module_state, module=app, enabled=False),
				{"module": app, "enabled": False},
			)
		self.assertEqual(sorted(self.site.config[CLOSED_KEY]), list(MODULES))
		self.assertEqual(sum(len(records) for records in self.site.stores.values()), 3)

		for app in MODULES:
			self.assertEqual(
				self.site.request(set_module_state, module=app, enabled=True),
				{"module": app, "enabled": True},
			)
		self.assertNotIn(CLOSED_KEY, self.site.config)

		for app in MODULES:
			self.assertEqual(self.site.request(call, module=app, action="list"), [{"title": f"{app} record"}])
		self.assertEqual(sum(len(records) for records in self.site.stores.values()), 3)

	def test_cc_53_b_closed_module_creates_no_new_record(self):
		"""CC-53-B: while "notlar" is closed, a create call is refused and no record is written."""
		self.site.request(set_module_state, module="notlar", enabled=False)
		self.site.handler_calls.clear()

		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params='{"title": "Yeni"}')

		self.assertEqual(self.site.stores["notlar"], [])
		self.assertEqual(self.site.handler_calls, [])
		# The other modules stay open and keep working.
		self.site.request(call, module="etiket", action="create", params={"title": "Open module"})
		self.assertEqual(self.site.stores["etiket"], [{"title": "Open module"}])


class TestModuleCallEntry(TestCase):
	def setUp(self):
		self.site = _Site()

	def test_unknown_module_or_action_is_refused(self):
		for module, action in (("yok", "create"), ("notlar", "sil"), ("frappe", "create")):
			with self.assertRaises(frappe.PermissionError):
				self.site.request(call, module=module, action=action)
		self.assertEqual(self.site.handler_calls, [])

	def test_core_and_unknown_apps_cannot_be_closed(self):
		for module in ("platform_core", "frappe", "yok"):
			with self.assertRaises(frappe.PermissionError):
				self.site.request(set_module_state, module=module, enabled=False)
		self.assertEqual(self.site.config, {})

	def test_handler_outside_the_module_is_refused(self):
		self.site.hooks = lambda hook, app_name=None: {"create": ["etiket.api.create"]}
		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params={"title": "x"})
		self.assertEqual(self.site.handler_calls, [])

	def test_session_is_checked_before_the_state(self):
		with ExitStack() as stack:
			self.site.enter(stack)
			stack.enter_context(
				patch("platform_core.api.app_modules.require_session", side_effect=frappe.PermissionError)
			)
			with self.assertRaises(frappe.PermissionError):
				unwrap(call)(module="notlar", action="list")
		self.assertEqual(self.site.handler_calls, [])

	def test_endpoint_registration(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[call], ["POST"])
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[set_module_state], ["POST"])
		self.assertIn("platform_core.api.app_modules.call", hooks.website_user_allowed_methods)
		self.assertNotIn("platform_core.api.app_modules.set_module_state", hooks.website_user_allowed_methods)
