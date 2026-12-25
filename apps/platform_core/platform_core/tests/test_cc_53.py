# SPDX-License-Identifier: MIT
"""CC-53: a module is closed and opened again without losing its data.

Each test builds its own site: its own site config, its own installed apps and its own module
stores. "Three modules closed and opened again" and "a new record while closed" share nothing.
The module stores stand in for the doctypes each module owns. The core never writes them.
"""

from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core import hooks
from platform_core.api.app_modules import call, set_module_state
from platform_core.shell import app_modules

MODULES = ("belge", "etiket", "notlar")
CLOSED_KEY = "closed_app_modules"


class _Site:
	"""One isolated test site with three installed modules and a store per module."""

	def __init__(self):
		self.config: dict = {}
		self.stores: dict[str, list[dict]] = {app: [] for app in MODULES}
		self.handler_calls: list[tuple[str, str]] = []
		self.system_user = True
		self.website_methods: set = set()
		self.functions = {}
		for app in MODULES:
			self.functions[f"{app}.api.create"] = self._create(app)
			self.functions[f"{app}.api.list_records"] = self._list(app)
		for name, function in self.functions.items():
			function.__module__ = name.rpartition(".")[0]
		self.whitelisted = list(self.functions.values())
		self.allowed_methods = dict.fromkeys(self.whitelisted, ["POST"])
		self.overrides = {}

	def _create(self, app: str):
		def create(title: str):
			self.handler_calls.append((app, "create"))
			record = {"title": title}
			self.stores[app].append(record)
			return record

		return create

	def _list(self, app: str):
		def list_records():
			self.handler_calls.append((app, "list"))
			return list(self.stores[app])

		return list_records

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "override_whitelisted_methods":
			return self.overrides
		if hook == "app_module_actions" and app_name in MODULES:
			return {"create": [f"{app_name}.api.create"], "list": [f"{app_name}.api.list_records"]}
		return {}

	def update_site_config(self, key, new_value, validate=True):
		self.config[key] = new_value

	def enter(self, stack: ExitStack) -> None:
		stack.enter_context(patch("platform_core.api.app_modules.require_session"))
		stack.enter_context(patch("platform_core.api.app_modules.frappe.only_for"))
		stack.enter_context(patch.object(frappe.local, "conf", frappe._dict(self.config)))
		stack.enter_context(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		stack.enter_context(patch.object(frappe.local, "session", frappe._dict(user="member@example.com")))
		stack.enter_context(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", self.allowed_methods))
		if not getattr(frappe.local, "request", None):
			stack.enter_context(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
		stack.enter_context(patch.object(frappe, "whitelisted", self.whitelisted))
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
		stack.enter_context(
			patch("platform_core.shell.app_modules.is_system_user", side_effect=lambda: self.system_user)
		)
		stack.enter_context(
			patch(
				"platform_core.shell.app_modules.website_method_allowed",
				side_effect=lambda function: function in self.website_methods,
			)
		)

	def request(self, function, **kwargs):
		"""One HTTP request. The site config is read again, as Frappe does for each request."""
		with ExitStack() as stack:
			self.enter(stack)
			return unwrap(function)(**kwargs)

	def run(self, function, *args, **kwargs):
		"""Run a hook of the core in one request of this site."""
		with ExitStack() as stack:
			self.enter(stack)
			return function(*args, **kwargs)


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
		self.assertEqual(self.site.config[CLOSED_KEY], list(MODULES))
		self.assertEqual(sum(len(records) for records in self.site.stores.values()), 3)

		for app in MODULES:
			self.assertEqual(
				self.site.request(set_module_state, module=app, enabled=True),
				{"module": app, "enabled": True},
			)
		self.assertEqual(self.site.config[CLOSED_KEY], [])

		for app in MODULES:
			self.assertEqual(self.site.request(call, module=app, action="list"), [{"title": f"{app} record"}])
		self.assertEqual(sum(len(records) for records in self.site.stores.values()), 3)

	def test_cc_53_b_closed_module_creates_no_new_record(self):
		"""CC-53-B: while "notlar" is closed, a create call is refused and no record is written."""
		self.site.request(set_module_state, module="notlar", enabled=False)
		self.site.handler_calls.clear()

		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params='{"title": "New"}')

		self.assertEqual(self.site.stores["notlar"], [])
		self.assertEqual(self.site.handler_calls, [])
		# The other modules stay open and keep working.
		self.site.request(call, module="etiket", action="create", params={"title": "Open module"})
		self.assertEqual(self.site.stores["etiket"], [{"title": "Open module"}])


class TestClosedModuleOtherEntries(TestCase):
	"""A closed module is also closed for direct method calls and for new records from any entry."""

	def setUp(self):
		self.site = _Site()
		self.site.config[CLOSED_KEY] = ["notlar"]

	def _direct(self, path: str, cmd: str | None = None):
		request = SimpleNamespace(path=path)
		form = frappe._dict(cmd=cmd) if cmd else frappe._dict()
		with (
			patch.object(frappe.local, "request", request, create=True),
			patch.object(frappe.local, "form_dict", form),
		):
			self.site.run(app_modules.guard_closed_module_request)

	def test_direct_method_call_into_a_closed_module_is_refused(self):
		for path, cmd in (
			("/api/method/notlar.api.create", None),
			("/api/v2/method/notlar.api.create", None),
			("/api/v1/method/notlar.api.create", "frappe.ping"),
			("/", "notlar.api.create"),
		):
			with self.subTest(path=path, cmd=cmd), self.assertRaises(frappe.PermissionError):
				self._direct(path, cmd)
		self._direct("/api/method/etiket.api.create")
		self._direct("/api/method/platform_core.api.app_modules.set_module_state")

	def test_overridden_command_cannot_enter_closed_module(self):
		self.site.overrides["frappe.ping"] = ["notlar.api.create"]
		with self.assertRaises(frappe.PermissionError):
			self._direct("/api/v1/method/frappe.ping")

	def test_new_record_of_a_closed_module_is_refused(self):
		doc = SimpleNamespace(doctype="Note")
		with patch("platform_core.shell.app_modules.frappe.get_doctype_app", return_value="notlar"):
			with self.assertRaises(frappe.PermissionError):
				self.site.run(app_modules.refuse_closed_module_insert, doc)
		with patch("platform_core.shell.app_modules.frappe.get_doctype_app", return_value="etiket"):
			self.site.run(app_modules.refuse_closed_module_insert, doc)

	def test_migration_may_still_write_a_closed_module(self):
		doc = SimpleNamespace(doctype="Note")
		with (
			ExitStack() as stack,
			patch("platform_core.shell.app_modules.frappe.get_doctype_app", return_value="notlar"),
		):
			self.site.enter(stack)
			frappe.local.flags.in_migrate = True
			app_modules.refuse_closed_module_insert(doc)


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

	def test_closing_keeps_a_list_closed_by_another_request(self):
		self.site.request(set_module_state, module="belge", enabled=False)
		self.site.request(set_module_state, module="etiket", enabled=False)
		self.assertEqual(self.site.config[CLOSED_KEY], ["belge", "etiket"])

	def test_handler_outside_the_module_is_refused(self):
		self.site.hooks = lambda hook, app_name=None: {"create": ["etiket.api.create"]}
		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params={"title": "x"})
		self.assertEqual(self.site.handler_calls, [])

	def test_foreign_function_is_refused_even_under_local_alias(self):
		self.site.functions["notlar.api.create"].__module__ = "etiket.api"
		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params={"title": "x"})
		self.assertEqual(self.site.handler_calls, [])

	def test_manual_configuration_cannot_close_framework(self):
		self.site.config[CLOSED_KEY] = ["platform_core", "frappe", "notlar"]
		self.assertEqual(self.site.run(app_modules.closed_modules), {"notlar"})
		self.site.request(set_module_state, module="notlar", enabled=True)
		self.assertEqual(self.site.config[CLOSED_KEY], [])

	def test_get_only_handler_will_not_run_on_post(self):
		self.site.allowed_methods[self.site.functions["notlar.api.create"]] = ["GET"]
		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params={"title": "x"})
		self.assertEqual(self.site.handler_calls, [])

	def test_invalid_switch_leaves_configuration_unchanged(self):
		with self.assertRaises(frappe.ValidationError):
			self.site.request(set_module_state, module="notlar", enabled="other")
		self.assertFalse(self.site.config)

	def test_handler_that_is_not_whitelisted_is_refused(self):
		self.site.whitelisted.remove(self.site.functions["notlar.api.create"])
		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params={"title": "x"})
		self.assertEqual(self.site.handler_calls, [])

	def test_portal_user_reaches_only_website_methods(self):
		self.site.system_user = False
		with self.assertRaises(frappe.PermissionError):
			self.site.request(call, module="notlar", action="create", params={"title": "x"})
		self.assertEqual(self.site.handler_calls, [])
		self.site.website_methods.add(self.site.functions["notlar.api.create"])
		self.site.request(call, module="notlar", action="create", params={"title": "x"})
		self.assertEqual(self.site.stores["notlar"], [{"title": "x"}])

	def test_unknown_and_permission_arguments_are_dropped(self):
		params = {"title": "x", "ignore_permissions": True, "extra": 1}
		self.assertEqual(
			self.site.request(call, module="notlar", action="create", params=params), {"title": "x"}
		)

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
		self.assertIn("platform_core.shell.app_modules.guard_closed_module_request", hooks.before_request)
		self.assertIn(
			"platform_core.shell.app_modules.refuse_closed_module_insert",
			hooks.doc_events["*"]["before_insert"],
		)
