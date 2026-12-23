# SPDX-License-Identifier: MIT
"""CC-57: module settings stay apart.

Each test builds its own site: its own site config, its own installed apps and its own module code.
"Two modules with the same color key" and "the read of an undefined module" share nothing.
The module code is a real function whose globals carry the module's package name, as Frappe loads it.
"""

from contextlib import ExitStack
from inspect import Parameter, signature, unwrap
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
	def module_function(app: str, body=_theme):
		"""Return `body` (the theme action by default) as module `app` would define it in `app/api.py`."""
		namespace = {
			"__name__": f"{app}.api",
			"__builtins__": __builtins__,
			"module_settings": app_modules.module_settings,
		}
		function = FunctionType(body.__code__, namespace, "theme")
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
				for name, candidate_setting in self.declarations.get(app, {}).items():
					merged.setdefault(name, []).append(candidate_setting)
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
		for candidate_setting in ({"a": 1}, ["x"], "x" * 141, float("nan"), float("inf")):
			with self.subTest(candidate_setting=candidate_setting), self.assertRaises(frappe.ValidationError):
				self.site.request(set_module_setting, module="belge", key="color", setting_value=candidate_setting)
		self.assertEqual(self.site.config, {})

	def test_endpoint_registration(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[set_module_setting], ["POST"])


def _own_reader():
	"""Module code that keeps the object the core returns."""
	return module_settings()  # noqa: F821 - bound per module


def _read_color_with(reader):
	"""Module code that reads the color through a settings object it was handed."""
	return reader.get("color")


def _try_to_write(reader):
	"""Module code that tries every write path on the object the core returned."""
	return reader.set("color", "#bad000")


class _Lock:
	"""Stand-in for filelock. It records each lock name and may run a step while the caller waits."""

	def __init__(self, while_waiting=None):
		self.names: list[str] = []
		self.held = False
		self.while_waiting = while_waiting

	def __call__(self, name, *args, **kwargs):
		lock = self

		class _Held:
			def __enter__(self):
				lock.names.append(name)
				if lock.while_waiting:
					lock.while_waiting()
				lock.held = True

			def __exit__(self, *exc):
				lock.held = False
				return False

		return _Held()


class TestReadOnlySettingsObject(TestCase):
	"""module_settings() returns an object that only reads, and only for its own module."""

	def setUp(self):
		self.site = _Site({"belge": {"color": "#111111"}, "etiket": {"color": "#222222"}})

	def _reader(self, stack: ExitStack, app: str = "belge"):
		self.site.enter(stack)
		return _Site.module_function(app, _own_reader)()

	def test_object_has_no_write_method(self):
		with ExitStack() as stack:
			reader = self._reader(stack)
			self.assertFalse(hasattr(reader, "set"))
			with self.assertRaises(AttributeError):
				_Site.module_function("belge", _try_to_write)(reader)
		self.assertEqual(self.site.config, {})

	def test_module_code_cannot_store_a_setting_without_the_role(self):
		"""Module code that builds the writer itself is still stopped by the role check."""
		with ExitStack() as stack:
			self.site.enter(stack)
			stack.enter_context(patch.object(frappe, "only_for", side_effect=frappe.PermissionError))
			with self.assertRaises(frappe.PermissionError):
				app_modules.ModuleSettings("belge", SITE).set("color", "#bad000")
		self.assertEqual(self.site.config, {})

	def test_app_and_site_cannot_be_changed(self):
		with ExitStack() as stack:
			reader = self._reader(stack)
			for field in ("app", "site", "_app", "extra"):
				with self.subTest(field=field, how="assignment"), self.assertRaises(AttributeError):
					setattr(reader, field, "etiket")
				with self.subTest(field=field, how="object.__setattr__"), self.assertRaises(AttributeError):
					object.__setattr__(reader, field, "etiket")
			with self.assertRaises(AttributeError):
				del reader.app
			with self.assertRaises(TypeError):
				reader[0] = "etiket"
			self.assertFalse(hasattr(reader, "__dict__"))
			self.assertEqual((reader.app, reader.site), ("belge", SITE))
			self.assertEqual(_Site.module_function("belge", _read_color_with)(reader), "#111111")

	def test_reader_cannot_be_subclassed(self):
		with self.assertRaises(TypeError):
			type("Forged", (app_modules.ModuleSettingsReader,), {})

	def test_reader_of_one_module_is_refused_in_another_module(self):
		with ExitStack() as stack:
			reader = self._reader(stack, "belge")
			with self.assertRaises(frappe.PermissionError):
				_Site.module_function("etiket", _read_color_with)(reader)

	def test_forged_reader_of_another_module_is_refused(self):
		with ExitStack() as stack:
			self.site.enter(stack)
			forged = app_modules.ModuleSettingsReader("belge", SITE)
			with self.assertRaises(frappe.PermissionError):
				_Site.module_function("etiket", _read_color_with)(forged)

	def test_reader_stops_reading_after_the_module_is_closed(self):
		with ExitStack() as stack:
			reader = self._reader(stack)
			frappe.local.conf["closed_app_modules"] = ["belge"]
			with self.assertRaises(frappe.PermissionError):
				_Site.module_function("belge", _read_color_with)(reader)

	def test_reader_of_another_site_is_refused(self):
		with ExitStack() as stack:
			self.site.enter(stack)
			forged = app_modules.ModuleSettingsReader("belge", "beta.example")
			with self.assertRaises(frappe.PermissionError):
				_Site.module_function("belge", _read_color_with)(forged)


class TestWriteChecksUnderTheLock(TestCase):
	"""ModuleSettings.set checks the caller and the module's current state itself, under the shared lock."""

	def setUp(self):
		self.site = _Site({"belge": {"color": "#111111"}, "etiket": {"color": "#222222"}})

	def _set(self, app="belge", site=SITE, lock=None, only_for=None, name="color", candidate_setting="#aa0000"):
		with ExitStack() as stack:
			self.site.enter(stack)
			if lock is not None:
				stack.enter_context(patch("platform_core.shell.app_modules.filelock", lock))
			if only_for is not None:
				stack.enter_context(patch.object(frappe, "only_for", only_for))
			return app_modules.ModuleSettings(app, site).set(name, candidate_setting)

	def test_direct_write_without_the_role_is_refused(self):
		def only_for(role, *args, **kwargs):
			self.assertEqual(role, "System Manager")
			raise frappe.PermissionError

		with self.assertRaises(frappe.PermissionError):
			self._set(only_for=only_for)
		self.assertEqual(self.site.config, {})

	def test_role_is_checked_again_while_the_lock_is_held(self):
		lock = _Lock()
		seen = []

		def only_for(role, *args, **kwargs):
			seen.append((role, lock.held))

		self._set(lock=lock, only_for=only_for)
		self.assertIn(("System Manager", True), seen)

	def test_role_lost_while_waiting_for_the_lock_is_refused(self):
		state = {"allowed": True}

		def only_for(role, *args, **kwargs):
			if not state["allowed"]:
				raise frappe.PermissionError

		lock = _Lock(while_waiting=lambda: state.update(allowed=False))
		with self.assertRaises(frappe.PermissionError):
			self._set(lock=lock, only_for=only_for)
		self.assertEqual(self.site.config, {})

	def test_direct_write_to_unknown_or_core_module_is_refused(self):
		for app in ("yok", "frappe", "platform_core", None):
			with self.subTest(app=app), self.assertRaises(frappe.PermissionError):
				self._set(app=app)
		self.assertEqual(self.site.config, {})

	def test_direct_write_for_another_site_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self._set(site="beta.example")
		self.assertEqual(self.site.config, {})

	def test_write_to_a_closed_module_is_refused(self):
		self.site.config["closed_app_modules"] = ["belge"]
		with self.assertRaises(frappe.PermissionError):
			self.site.request(set_module_setting, module="belge", key="color", setting_value="#aa0000")
		self.assertEqual(self.site.config, {"closed_app_modules": ["belge"]})

	def test_module_closed_while_waiting_for_the_lock_is_refused(self):
		"""The request's cached config still says open. The fresh read under the lock decides."""
		lock = _Lock(while_waiting=lambda: self.site.config.update(closed_app_modules=["belge"]))
		with self.assertRaises(frappe.PermissionError):
			self._set(lock=lock)
		self.assertEqual(self.site.config, {"closed_app_modules": ["belge"]})

	def test_write_uses_the_lock_of_set_state_and_module_setup(self):
		lock = _Lock()
		writes = []
		original = self.site.update_site_config

		def update(key, new_value, validate=True):
			writes.append((key, lock.held))
			original(key, new_value, validate)

		self.site.update_site_config = update
		self._set(lock=lock)
		self.assertEqual(lock.names, [app_modules.CLOSED_KEY])
		self.assertEqual(writes, [(SETTINGS_KEY, True)])

	def test_setting_written_during_a_state_change_is_kept(self):
		"""A close and a setting change take turns on one lock, so both stay in the site config."""
		lock = _Lock()
		with ExitStack() as stack:
			self.site.enter(stack)
			stack.enter_context(patch("platform_core.shell.app_modules.filelock", lock))
			app_modules.set_state("etiket", False)
			app_modules.ModuleSettings("belge", SITE).set("color", "#aa0000")
		self.assertEqual(lock.names, [app_modules.CLOSED_KEY, app_modules.CLOSED_KEY])
		self.assertEqual(
			self.site.config,
			{"closed_app_modules": ["etiket"], SETTINGS_KEY: {f"{SITE}:belge:color": "#aa0000"}},
		)

	def test_write_keeps_the_settings_of_other_modules(self):
		self.site.config[SETTINGS_KEY] = {f"{SITE}:etiket:color": "#0000aa"}
		self._set()
		self.assertEqual(
			self.site.config[SETTINGS_KEY],
			{f"{SITE}:etiket:color": "#0000aa", f"{SITE}:belge:color": "#aa0000"},
		)


class TestSettingValueIsRequired(TestCase):
	"""The endpoint stores nothing without a value. An explicit null is a value."""

	def setUp(self):
		self.site = _Site({"belge": {"color": "#111111"}})

	def test_setting_value_has_no_default(self):
		parameter = signature(unwrap(set_module_setting)).parameters["setting_value"]
		self.assertIs(parameter.default, Parameter.empty)

	def test_missing_value_stores_nothing(self):
		self.site.config[SETTINGS_KEY] = {f"{SITE}:belge:color": "#aa0000"}
		with self.assertRaises(TypeError):
			self.site.request(set_module_setting, module="belge", key="color")
		self.assertEqual(self.site.config, {SETTINGS_KEY: {f"{SITE}:belge:color": "#aa0000"}})
		self.assertEqual(self.site.theme("belge"), {"color": "#aa0000"})

	def test_explicit_null_is_stored(self):
		self.site.request(set_module_setting, module="belge", key="color", setting_value="#aa0000")
		self.assertEqual(
			self.site.request(set_module_setting, module="belge", key="color", setting_value=None),
			{"module": "belge", "key": "color", "value": None},
		)
		self.assertEqual(self.site.config[SETTINGS_KEY], {f"{SITE}:belge:color": None})
		self.assertEqual(self.site.theme("belge"), {"color": None})
