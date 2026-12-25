# SPDX-License-Identifier: MIT
"""CC-67: only the extension names and versions on the organisation's approved list are installed.

The organisation keeps its list in the site config of its own site:

	"approved_extensions": {"label_notes": ["1.0.0"]}

Each case builds its own trial area in its own temporary directory: one site folder with its own
`site_config.json` and one module package with its own `__version__`. The "approved label version"
and the "unapproved new version" cases share no file, no module name and no site record.

The install runs through Frappe's real `install_app`, the upgrade through Frappe's real
`SiteMigration.run`. The steps that write the site are test doubles that only record their calls.
"""

import json
import sys
import tempfile
from contextlib import ExitStack
from inspect import unwrap
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe
from frappe import installer, migrate

from platform_core import hooks
from platform_core.api.app_modules import check_module_approval
from platform_core.shell import approved_extensions
from platform_core.shell.app_modules import closed_modules
from platform_core.shell.approved_extensions import UnapprovedExtensionError

INSTALL_HOOK = "platform_core.shell.approved_extensions.refuse_unapproved_install"
MIGRATE_HOOK = "platform_core.shell.approved_extensions.keep_approved_versions"


class _SyncReachedError(Exception):
	"""The install passed every check and reached the doctype sync."""


class _TrialArea:
	"""One isolated site with one module package and its own record of site writes."""

	def __init__(self, test: TestCase, app: str, code_version: str, approved: dict | None) -> None:
		folder = tempfile.TemporaryDirectory(prefix="cc-67-")
		test.addCleanup(folder.cleanup)
		self.root = Path(folder.name)
		self.app = app
		package = self.root / "apps" / app
		package.mkdir(parents=True)
		(package / "__init__.py").write_text(f'__version__ = "{code_version}"\n', encoding="utf-8")
		# The CC-55 core range check runs first in the same hook list. The module supports core 16.
		(package / "pyproject.toml").write_text(
			f'[project]\nname = "{app}"\n\n[tool.bench.frappe-dependencies]\nfrappe = ">=16.0.0,<17.0.0"\n',
			encoding="utf-8",
		)
		self.site_path = self.root / "sites" / "trial.local"
		self.site_path.mkdir(parents=True)
		config = {"db_name": "trial"}
		if approved is not None:
			config["approved_extensions"] = approved
		(self.site_path / "site_config.json").write_text(json.dumps(config), encoding="utf-8")
		# The recorded version is what Frappe's "Installed Applications" holds for the site.
		self.recorded_versions: dict[str, str] = {}
		self.installed = ["frappe", "platform_core"]
		self.site_writes: list[str] = []
		test.addCleanup(sys.modules.pop, app, None)

	def source_path(self, app: str, *joins: str) -> str:
		if app != self.app:
			raise ImportError(app)
		return str(self.root / "apps" / app / Path(*joins))

	def get_hooks(self, hook=None, default=None, app_name=None):
		if hook is None and app_name:
			return frappe._dict()
		if hook == "before_app_install":
			return list(getattr(hooks, "before_app_install", []))
		if hook == "before_migrate":
			# Only the platform_core hook of this check runs. Other hooks need a real database.
			return [MIGRATE_HOOK] if app_name == "platform_core" else []
		if hook == "override_doctype_class":
			return {}
		return default if default is not None else []

	def add_module_defs(self, app, ignore_if_duplicate=False):
		self.site_writes.append(f"module_defs:{app}")

	def sync_for(self, app, force=False, reset_permissions=False):
		self.site_writes.append(f"sync:{app}")
		raise _SyncReachedError(app)

	def recorded_version(self, app: str) -> str | None:
		return self.recorded_versions.get(app)

	def run_schema_updates(self):
		self.site_writes.append("schema_updates")

	def post_schema_updates(self):
		# Frappe's update_versions() runs here and records the new code version.
		self.site_writes.append("update_versions")
		self.recorded_versions[self.app] = sys.modules[self.app].__version__

	def enter(self, stack: ExitStack) -> None:
		stack.enter_context(patch.object(sys, "path", [str(self.root / "apps"), *sys.path]))
		stack.enter_context(patch.object(frappe, "__version__", "16.2.0"))
		stack.enter_context(patch.object(frappe, "get_app_source_path", self.source_path))
		stack.enter_context(patch.object(frappe.local, "flags", frappe._dict()))
		stack.enter_context(patch.object(frappe.local, "site_path", str(self.site_path)))
		stack.enter_context(patch.object(frappe.local, "sites_path", str(self.site_path.parent)))
		stack.enter_context(patch.object(frappe.local, "app_modules", {self.app: []}))
		stack.enter_context(patch.object(frappe, "get_hooks", self.get_hooks))
		stack.enter_context(
			patch.object(frappe, "get_all_apps", return_value=["frappe", "platform_core", self.app])
		)
		stack.enter_context(patch.object(frappe, "get_installed_apps", lambda *a, **k: list(self.installed)))
		stack.enter_context(patch.object(frappe, "clear_cache"))
		stack.enter_context(patch.object(frappe, "only_for"))
		stack.enter_context(patch.object(frappe, "db", MagicMock()))
		stack.enter_context(patch.object(installer, "add_module_defs", self.add_module_defs))
		stack.enter_context(patch("frappe.model.sync.sync_for", self.sync_for))
		stack.enter_context(patch("platform_core.api.app_modules.require_session"))
		stack.enter_context(patch.object(approved_extensions, "recorded_version", self.recorded_version))
		# The migration runs without bench services and without a database connection.
		stack.enter_context(patch.object(migrate, "DBQueryProgressMonitor", MagicMock()))
		stack.enter_context(patch("frappe.utils.synchronization.filelock", MagicMock()))
		# SiteMigration.run ends with frappe.destroy(). The test keeps its own frappe.local.
		stack.enter_context(patch.object(frappe, "destroy"))
		stack.enter_context(patch.object(migrate.SiteMigration, "setUp", lambda migration: None))
		stack.enter_context(patch.object(migrate.SiteMigration, "tearDown", lambda migration: None))
		stack.enter_context(
			patch.object(migrate.SiteMigration, "required_services_running", lambda migration: True)
		)
		stack.enter_context(
			patch.object(
				migrate.SiteMigration, "run_schema_updates", lambda migration: self.run_schema_updates()
			)
		)
		stack.enter_context(
			patch.object(
				migrate.SiteMigration, "post_schema_updates", lambda migration: self.post_schema_updates()
			)
		)
		stack.enter_context(patch("frappe.installer.sync_module_defs", return_value=[]))

	def migrate(self) -> None:
		migrate.SiteMigration().run(site=None)


class TestApprovedLabelVersion(TestCase):
	"""CC-67-A: a version on the organisation's list can be installed."""

	def test_cc_67_a_listed_label_version_installs(self):
		trial = _TrialArea(self, "label_notes", "1.0.0", {"label_notes": ["1.0.0"]})
		with ExitStack() as stack:
			trial.enter(stack)
			answer = unwrap(check_module_approval)("label_notes")
			with self.assertRaises(_SyncReachedError):
				installer.install_app("label_notes")

		self.assertEqual(
			answer,
			{
				"module": "label_notes",
				"version": "1.0.0",
				"approved_versions": ["1.0.0"],
				"approved": True,
			},
		)
		self.assertEqual(trial.site_writes, ["module_defs:label_notes", "sync:label_notes"])

	def test_cc_67_a_listed_new_version_upgrades_on_migrate(self):
		trial = _TrialArea(self, "label_upgrade", "1.1.0", {"label_upgrade": ["1.0.0", "1.1.0"]})
		trial.installed.append("label_upgrade")
		trial.recorded_versions["label_upgrade"] = "1.0.0"
		with ExitStack() as stack:
			trial.enter(stack)
			trial.migrate()

		self.assertEqual(trial.site_writes, ["schema_updates", "update_versions"])
		self.assertEqual(trial.recorded_versions["label_upgrade"], "1.1.0")

	def test_cc_67_a_platform_core_registers_both_checks(self):
		self.assertIn(INSTALL_HOOK, hooks.before_app_install)
		self.assertIn(MIGRATE_HOOK, hooks.before_migrate)


class TestUnapprovedNewVersion(TestCase):
	"""CC-67-B: a new version that is not on the list is refused and the current version stays active."""

	def test_cc_67_b_unapproved_new_version_keeps_current_version_active(self):
		trial = _TrialArea(self, "label_pending", "2.0.0", {"label_pending": ["1.0.0"]})
		trial.installed.append("label_pending")
		trial.recorded_versions["label_pending"] = "1.0.0"
		with ExitStack() as stack:
			trial.enter(stack)
			answer = unwrap(check_module_approval)("label_pending")
			with self.assertRaises(UnapprovedExtensionError) as refused:
				trial.migrate()
			still_open = "label_pending" not in closed_modules()

		self.assertEqual(answer["approved"], False)
		self.assertEqual(answer["version"], "2.0.0")
		self.assertEqual(answer["approved_versions"], ["1.0.0"])
		self.assertIn("2.0.0", answer["message"])
		self.assertEqual(str(refused.exception), answer["message"])
		# Nothing of the new version reached the site. The recorded version is still 1.0.0.
		self.assertEqual(trial.site_writes, [])
		self.assertEqual(trial.recorded_versions["label_pending"], "1.0.0")
		self.assertTrue(still_open)

	def test_cc_67_b_unlisted_version_of_a_new_module_is_refused_before_any_site_write(self):
		trial = _TrialArea(self, "label_fresh", "1.2.0", {"label_fresh": ["1.0.0"]})
		with ExitStack() as stack:
			trial.enter(stack)
			with self.assertRaises(UnapprovedExtensionError):
				installer.install_app("label_fresh")

		self.assertEqual(trial.site_writes, [])

	def test_cc_67_b_unlisted_module_name_is_refused(self):
		trial = _TrialArea(self, "label_other", "1.0.0", {"label_notes": ["1.0.0"]})
		with ExitStack() as stack:
			trial.enter(stack)
			answer = unwrap(check_module_approval)("label_other")
			with self.assertRaises(UnapprovedExtensionError):
				installer.install_app("label_other")

		self.assertEqual(answer["approved"], False)
		self.assertEqual(answer["approved_versions"], [])
		self.assertEqual(trial.site_writes, [])

	def test_cc_67_b_unchanged_version_migrates_after_the_list_changes(self):
		trial = _TrialArea(self, "label_kept", "1.0.0", {"label_kept": ["1.1.0"]})
		trial.installed.append("label_kept")
		trial.recorded_versions["label_kept"] = "1.0.0"
		with ExitStack() as stack:
			trial.enter(stack)
			trial.migrate()

		self.assertEqual(trial.site_writes, ["schema_updates", "update_versions"])
		self.assertEqual(trial.recorded_versions["label_kept"], "1.0.0")

	def test_cc_67_b_malformed_list_refuses_every_extension(self):
		trial = _TrialArea(self, "label_broken", "1.0.0", ["label_broken"])
		with ExitStack() as stack:
			trial.enter(stack)
			with self.assertRaises(UnapprovedExtensionError):
				installer.install_app("label_broken")

		self.assertEqual(trial.site_writes, [])

	def test_cc_67_site_without_a_list_keeps_installs_open(self):
		trial = _TrialArea(self, "label_free", "1.0.0", None)
		with ExitStack() as stack:
			trial.enter(stack)
			answer = unwrap(check_module_approval)("label_free")
			with self.assertRaises(_SyncReachedError):
				installer.install_app("label_free")

		self.assertEqual(answer["approved"], True)
		self.assertIsNone(answer["approved_versions"])

	def test_cc_67_check_endpoint_refuses_an_app_that_is_not_on_the_bench(self):
		trial = _TrialArea(self, "label_notes", "1.0.0", {"label_notes": ["1.0.0"]})
		with ExitStack() as stack:
			trial.enter(stack)
			with self.assertRaises(frappe.PermissionError):
				unwrap(check_module_approval)("../label_notes")

	def test_cc_67_check_endpoint_is_for_the_system_manager_only(self):
		trial = _TrialArea(self, "label_notes", "1.0.0", {"label_notes": ["1.0.0"]})
		with ExitStack() as stack:
			trial.enter(stack)
			stack.enter_context(patch.object(frappe, "only_for", side_effect=frappe.PermissionError))
			with self.assertRaises(frappe.PermissionError):
				unwrap(check_module_approval)("label_notes")
