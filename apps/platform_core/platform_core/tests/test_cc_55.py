# SPDX-License-Identifier: MIT
"""CC-55: a module that needs another core version is refused before the install writes to the site.

A module declares the core versions it supports in `[tool.bench.frappe-dependencies]` of its
`pyproject.toml`. Each case writes its own module folder in its own temporary directory, so
"a range of 16 on core 16.2" and "a module that wants only 15" share nothing.

The install runs through Frappe's real `install_app`. The steps that write the site, module
definitions and the doctype sync, are test doubles that only record their calls.
"""

import tempfile
from contextlib import ExitStack
from inspect import unwrap
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe import installer

from platform_core import hooks
from platform_core.api.app_modules import check_module_install
from platform_core.shell import core_compatibility
from platform_core.shell.core_compatibility import IncompatibleModuleError

HOOK = "platform_core.shell.core_compatibility.refuse_incompatible_install"


class _SyncReachedError(Exception):
	"""The install passed the version check and reached the doctype sync."""


class _Bench:
	"""One isolated bench folder with one module and its own record of site writes."""

	def __init__(self, test: TestCase, app: str, core_range: str, core_version: str) -> None:
		folder = tempfile.TemporaryDirectory(prefix="cc-55-")
		test.addCleanup(folder.cleanup)
		self.root = Path(folder.name)
		self.app = app
		self.core_version = core_version
		(self.root / app).mkdir()
		(self.root / app / "pyproject.toml").write_text(
			f'[project]\nname = "{app}"\n\n[tool.bench.frappe-dependencies]\nfrappe = "{core_range}"\n',
			encoding="utf-8",
		)
		self.site_writes: list[str] = []

	def source_path(self, app: str, *joins: str) -> str:
		if app != self.app:
			raise ImportError(app)
		return str(self.root / app / Path(*joins))

	def get_hooks(self, hook=None, default=None, app_name=None):
		if app_name:
			return frappe._dict()
		if hook == "before_app_install":
			# The installed platform_core app contributes its hook, as it does on a real site.
			return list(getattr(hooks, "before_app_install", []))
		return default if default is not None else {}

	def add_module_defs(self, app, ignore_if_duplicate=False):
		self.site_writes.append(f"module_defs:{app}")

	def sync_for(self, app, force=False, reset_permissions=False):
		self.site_writes.append(f"sync:{app}")
		raise _SyncReachedError(app)

	def enter(self, stack: ExitStack) -> None:
		stack.enter_context(patch.object(frappe, "__version__", self.core_version))
		stack.enter_context(patch.object(frappe.local, "flags", frappe._dict()))
		stack.enter_context(patch.object(frappe.local, "app_modules", {self.app: []}))
		stack.enter_context(patch.object(frappe, "get_app_source_path", self.source_path))
		stack.enter_context(patch.object(frappe, "get_hooks", self.get_hooks))
		stack.enter_context(
			patch.object(frappe, "get_all_apps", return_value=["frappe", "platform_core", self.app])
		)
		stack.enter_context(
			patch.object(frappe, "get_installed_apps", return_value=["frappe", "platform_core"])
		)
		stack.enter_context(patch.object(frappe, "clear_cache"))
		stack.enter_context(patch.object(frappe, "only_for"))
		stack.enter_context(patch.object(installer, "add_module_defs", self.add_module_defs))
		stack.enter_context(patch("frappe.model.sync.sync_for", self.sync_for))
		stack.enter_context(patch("platform_core.api.app_modules.require_session"))


class TestCompatibleModule(TestCase):
	"""CC-55-A: a module for the 16 range is accepted on core 16.2."""

	def test_cc_55_a_range_16_accepts_core_16_2_release(self):
		bench = _Bench(self, "modern_notes", ">=16.0.0,<17.0.0", "16.2.0")
		with ExitStack() as stack:
			bench.enter(stack)
			answer = unwrap(check_module_install)("modern_notes")
			with self.assertRaises(_SyncReachedError):
				installer.install_app("modern_notes")

		self.assertEqual(
			answer,
			{
				"module": "modern_notes",
				"core_version": "16.2.0",
				"supported_range": ">=16.0.0,<17.0.0",
				"compatible": True,
			},
		)
		self.assertEqual(bench.site_writes, ["module_defs:modern_notes", "sync:modern_notes"])

	def test_cc_55_a_platform_core_registers_the_install_check(self):
		self.assertIn(HOOK, hooks.before_app_install)


class TestIncompatibleModule(TestCase):
	"""CC-55-B: a module that wants only core 15 is shown as incompatible and nothing is written."""

	def test_cc_55_b_module_for_15_only_is_refused_before_any_site_write(self):
		bench = _Bench(self, "legacy_notes", ">=15.0.0,<16.0.0", "16.2.0")
		with ExitStack() as stack:
			bench.enter(stack)
			answer = unwrap(check_module_install)("legacy_notes")
			with self.assertRaises(IncompatibleModuleError) as refused:
				installer.install_app("legacy_notes")

		self.assertEqual(answer["compatible"], False)
		self.assertEqual(answer["supported_range"], ">=15.0.0,<16.0.0")
		self.assertEqual(answer["core_version"], "16.2.0")
		self.assertIn(">=15.0.0,<16.0.0", answer["message"])
		self.assertIn("16.2.0", answer["message"])
		self.assertEqual(str(refused.exception), answer["message"])
		self.assertEqual(bench.site_writes, [])

	def test_cc_55_b_module_without_a_core_range_is_refused(self):
		bench = _Bench(self, "unknown_notes", ">=16.0.0,<17.0.0", "16.2.0")
		(bench.root / "unknown_notes" / "pyproject.toml").write_text(
			'[project]\nname = "x"\n', encoding="utf-8"
		)
		with ExitStack() as stack:
			bench.enter(stack)
			answer = unwrap(check_module_install)("unknown_notes")
			with self.assertRaises(IncompatibleModuleError):
				installer.install_app("unknown_notes")

		self.assertEqual(answer["compatible"], False)
		self.assertIsNone(answer["supported_range"])
		self.assertEqual(bench.site_writes, [])

	def test_cc_55_b_check_endpoint_refuses_an_app_that_is_not_on_the_bench(self):
		bench = _Bench(self, "modern_notes", ">=16.0.0,<17.0.0", "16.2.0")
		with ExitStack() as stack:
			bench.enter(stack)
			with self.assertRaises(frappe.PermissionError):
				unwrap(check_module_install)("missing_app")

	def test_cc_55_b_check_endpoint_is_for_the_system_manager_only(self):
		bench = _Bench(self, "modern_notes", ">=16.0.0,<17.0.0", "16.2.0")
		with ExitStack() as stack:
			bench.enter(stack)
			stack.enter_context(patch.object(frappe, "only_for", side_effect=frappe.PermissionError))
			with self.assertRaises(frappe.PermissionError):
				unwrap(check_module_install)("modern_notes")


class TestServiceObject(TestCase):
	"""The service takes the core version and the range reader through its constructor."""

	def test_service_uses_the_injected_version_and_reader(self):
		service = core_compatibility.CoreCompatibility("16.2", lambda app: ">=16,<17")
		self.assertTrue(service.check("any_app")["compatible"])
		service = core_compatibility.CoreCompatibility("16.2", lambda app: "==15.*")
		self.assertFalse(service.check("any_app")["compatible"])
		with self.assertRaises(IncompatibleModuleError):
			service.ensure("any_app")

	def test_malformed_range_counts_as_incompatible(self):
		service = core_compatibility.CoreCompatibility("16.2", lambda app: "sixteen")
		self.assertFalse(service.check("any_app")["compatible"])
