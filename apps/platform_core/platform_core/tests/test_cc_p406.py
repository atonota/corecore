# SPDX-License-Identifier: MIT
"""CC-P406: the install checks the SDK range a module asks for before it writes to the site.

A module declares the SDK versions it supports in `[tool.platform_core]` of its `pyproject.toml`.
Each case writes its own fake module in its own temporary directory, so the compatible and the
incompatible module share nothing.

The install runs through Frappe's real `install_app` with the `before_app_install` hooks of
platform_core. The steps that write the site, module definitions and the doctype sync, are test
doubles that only record their calls.
"""

import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe import installer

from platform_core import hooks
from platform_core.sdk import SDK_VERSION
from platform_core.sdk import compatibility
from platform_core.sdk.compatibility import LEGACY_SDK_RANGE, IncompatibleSdkError

HOOK = "platform_core.sdk.compatibility.refuse_incompatible_sdk"
CORE_VERSION = "16.56.0"


class _SyncReachedError(Exception):
	"""The install passed every check and reached the doctype sync."""


class _Bench:
	"""One isolated bench folder with one fake module and its own record of site writes."""

	def __init__(self, test: TestCase, app: str, pyproject: str) -> None:
		folder = tempfile.TemporaryDirectory(prefix="cc-p406-")
		test.addCleanup(folder.cleanup)
		self.root = Path(folder.name)
		self.app = app
		(self.root / app).mkdir()
		(self.root / app / "pyproject.toml").write_text(pyproject, encoding="utf-8")
		self.site_writes: list[str] = []

	def source_path(self, app: str, *joins: str) -> str:
		if app != self.app:
			raise ImportError(app)
		return str(self.root / app / Path(*joins))

	def get_hooks(self, hook=None, default=None, app_name=None):
		if app_name:
			return frappe._dict()
		if hook == "before_app_install":
			# The installed platform_core app contributes its hooks, as it does on a real site.
			return list(getattr(hooks, "before_app_install", []))
		return default if default is not None else {}

	def add_module_defs(self, app, ignore_if_duplicate=False):
		self.site_writes.append(f"module_defs:{app}")

	def sync_for(self, app, force=False, reset_permissions=False):
		self.site_writes.append(f"sync:{app}")
		raise _SyncReachedError(app)

	def enter(self, stack: ExitStack) -> None:
		stack.enter_context(patch.object(frappe, "__version__", CORE_VERSION))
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
		stack.enter_context(patch.object(frappe, "get_site_config", return_value=frappe._dict()))
		stack.enter_context(patch.object(frappe, "clear_cache"))
		# The installing user is a System Manager, as `bench install-app` runs as Administrator.
		stack.enter_context(patch.object(frappe, "only_for"))
		stack.enter_context(patch.object(installer, "add_module_defs", self.add_module_defs))
		stack.enter_context(patch("frappe.model.sync.sync_for", self.sync_for))


def _pyproject(app: str, sdk_range: str | None) -> str:
	text = f'[project]\nname = "{app}"\n\n[tool.bench.frappe-dependencies]\nfrappe = ">=16.0.0,<17.0.0"\n'
	if sdk_range is not None:
		text += f'\n[tool.platform_core]\nsdk = "{sdk_range}"\n'
	return text


class TestIncompatibleSdkRange(TestCase):
	"""CC-P406-A: a module that asks for an incompatible SDK range stops before the install starts."""

	def test_cc_p406_a_incompatible_sdk_range_stops_install_without_site_record(self):
		bench = _Bench(self, "future_notes", _pyproject("future_notes", ">=2.0.0,<3.0.0"))
		with ExitStack() as stack:
			bench.enter(stack)
			with self.assertRaises(IncompatibleSdkError) as refused:
				installer.install_app("future_notes")

		self.assertIn(">=2.0.0,<3.0.0", str(refused.exception))
		self.assertIn(SDK_VERSION, str(refused.exception))
		self.assertEqual(bench.site_writes, [])

	def test_cc_p406_a_malformed_sdk_range_stops_install(self):
		bench = _Bench(self, "broken_notes", _pyproject("broken_notes", "one point oh"))
		with ExitStack() as stack:
			bench.enter(stack)
			with self.assertRaises(IncompatibleSdkError):
				installer.install_app("broken_notes")

		self.assertEqual(bench.site_writes, [])

	def test_cc_p406_a_sdk_check_joins_the_existing_install_step(self):
		self.assertEqual(
			hooks.before_app_install[:2],
			["platform_core.shell.core_compatibility.refuse_incompatible_install", HOOK],
		)


class TestCompatibleSdkRange(TestCase):
	"""CC-P406-B: a module that asks for a compatible SDK range completes the install."""

	def test_cc_p406_b_compatible_sdk_range_completes_install(self):
		bench = _Bench(self, "modern_notes", _pyproject("modern_notes", ">=1.0.0,<2.0.0"))
		with ExitStack() as stack:
			bench.enter(stack)
			with self.assertRaises(_SyncReachedError):
				installer.install_app("modern_notes")

		self.assertEqual(bench.site_writes, ["module_defs:modern_notes", "sync:modern_notes"])

	def test_cc_p406_b_legacy_module_without_sdk_range_installs_under_sdk_1(self):
		bench = _Bench(self, "legacy_notes", _pyproject("legacy_notes", None))
		with ExitStack() as stack:
			bench.enter(stack)
			with self.assertRaises(_SyncReachedError):
				installer.install_app("legacy_notes")

		self.assertEqual(bench.site_writes, ["module_defs:legacy_notes", "sync:legacy_notes"])


# CC-P472: the exact edges of an SDK range and their nearest neighbours. Each row is
# (case, SDK version of the site, range the module asks for, expected install result).
SDK_EDGE_CASES = (
	("lower edge is included", "1.4.0", ">=1.4.0,<2.0.0", True),
	("upper edge is included", "1.4.0", ">=1.0.0,<=1.4.0", True),
	("short form equals the full version", "1.4.0", ">=1.4,<2", True),
	("lower neighbour above the site", "1.4.0", ">=1.4.1,<2.0.0", False),
	("exclusive upper equals the site", "1.4.0", ">=1.0.0,<1.4.0", False),
	("exclusive lower equals the site", "1.4.0", ">1.4.0", False),
	("legacy range lowest version", "1.0.0", LEGACY_SDK_RANGE, True),
	("legacy range last minor and patch", "1.99.99", LEGACY_SDK_RANGE, True),
	("legacy range neighbour below", "0.9.9", LEGACY_SDK_RANGE, False),
	("legacy range next major", "2.0.0", LEGACY_SDK_RANGE, False),
	("prerelease of the next major", "2.0.0rc1", LEGACY_SDK_RANGE, False),
	("prerelease of the lower edge", "1.0.0rc1", LEGACY_SDK_RANGE, False),
	# The site runs Frappe 16.56.0, but a Frappe range written as an SDK range is still compared
	# with the SDK version.
	("Frappe range is not an SDK range", "1.4.0", ">=16.0.0,<17.0.0", False),
)


class TestSdkRangeEdges(TestCase):
	"""CC-P472: the install accepts the edges of the SDK range and refuses their outside neighbours."""

	def _install(self, sdk_version: str, sdk_range: str) -> _Bench:
		bench = _Bench(self, "edge_notes", _pyproject("edge_notes", sdk_range))
		with ExitStack() as stack:
			bench.enter(stack)
			stack.enter_context(patch.object(compatibility, "SDK_VERSION", sdk_version))
			installer.install_app("edge_notes")
		return bench

	def test_cc_p472_a_install_refuses_the_outside_neighbours_of_the_sdk_range(self):
		for case, sdk_version, sdk_range, _compatible in filter(lambda row: not row[3], SDK_EDGE_CASES):
			with self.subTest(case, sdk_version=sdk_version, sdk_range=sdk_range):
				with self.assertRaises(IncompatibleSdkError) as refused:
					self._install(sdk_version, sdk_range)
				self.assertIn(sdk_range, str(refused.exception))
				self.assertIn(sdk_version, str(refused.exception))

	def test_cc_p472_b_install_accepts_the_exact_edges_of_the_sdk_range(self):
		for case, sdk_version, sdk_range, _compatible in filter(lambda row: row[3], SDK_EDGE_CASES):
			with self.subTest(case, sdk_version=sdk_version, sdk_range=sdk_range):
				with self.assertRaises(_SyncReachedError):
					self._install(sdk_version, sdk_range)

	def test_cc_p472_undeclared_range_follows_the_legacy_edges(self):
		for sdk_version, compatible in (("1.0.0", True), ("1.99.99", True), ("2.0.0", False)):
			with self.subTest(sdk_version=sdk_version):
				service = compatibility.SdkCompatibility(sdk_version, lambda app: compatibility.NOT_DECLARED)
				self.assertIs(service.check("old_app")["compatible"], compatible)


class TestServiceObject(TestCase):
	"""The service takes the SDK version and the range reader through its constructor."""

	def test_sdk_has_its_own_three_part_version(self):
		self.assertRegex(SDK_VERSION, r"^\d+\.\d+\.\d+$")

	def test_service_uses_the_injected_version_and_reader(self):
		service = compatibility.SdkCompatibility("1.4.0", lambda app: ">=1.2,<2")
		self.assertTrue(service.check("any_app")["compatible"])
		service = compatibility.SdkCompatibility("1.4.0", lambda app: ">=1.5")
		self.assertFalse(service.check("any_app")["compatible"])
		with self.assertRaises(IncompatibleSdkError):
			service.ensure("any_app")

	def test_undeclared_range_is_refused_from_the_next_major_sdk(self):
		legacy = compatibility.SdkCompatibility("2.0.0", lambda app: compatibility.NOT_DECLARED)
		answer = legacy.check("old_app")
		self.assertFalse(answer["compatible"])
		self.assertEqual(answer["supported_range"], compatibility.LEGACY_SDK_RANGE)

	def test_unreadable_declaration_is_refused(self):
		service = compatibility.SdkCompatibility("1.0.0", lambda app: None)
		self.assertFalse(service.check("any_app")["compatible"])
