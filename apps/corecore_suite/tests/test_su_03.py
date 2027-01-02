# SPDX-License-Identifier: MIT
"""SU-03: the Corecore Suite connector is a separate Frappe app that installs and uninstalls cleanly.

- SU-03-A: installing `corecore_suite` on a company site adds the `suite_connector` module to the
  SDK registry; uninstalling it removes the module and the core keeps serving its other modules.
- SU-03-B: without Frappe Suite the core starts and the connector reports itself unavailable.

The tests enter through `Registry.current()` and `Registry.check_permission`, the path that
`platform_core.api.app_modules.call_action` uses. Frappe is a local stand-in for each tenant.
No real Suite, site data or network is used.
Run: python3.14 -B -m unittest discover -s apps/corecore_suite/tests -v
"""

import ast
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
for app_path in (REPO / "apps" / "corecore_suite", REPO / "apps" / "platform_core"):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

from corecore_suite import connector  # noqa: E402
from platform_core.sdk import Module, Registry  # noqa: E402
from platform_core.sdk.capabilities import NO_PROVIDER, choose_provider  # noqa: E402

MODULE = "corecore_suite.suite_connector"
MANAGER = "manager@ornek.test"
MEMBER = "member@ornek.test"


class CrmLeads(Module):
	"""Fake module the core serves with or without the connector."""

	actions = ("list_leads",)

	def permitted(self, action):
		return sys.modules["frappe"].session.user != "Guest"

	def list_leads(self):
		return ["LEAD-0001"]


class NotInstalled(ImportError):
	pass


def tenant(apps, suite_version=None, user=MANAGER):
	"""One company site: installed apps, the Suite version and the session user."""
	suite_hooks = importlib.import_module("corecore_suite.hooks")
	hooks = {"corecore_suite": suite_hooks.sdk_modules, "crm": [{"name": "leads", "version": "1.0.0",
		"actions": ["list_leads"], "module_class": "crm.leads.CrmLeads"}]}

	def get_attr(path):
		if path == "suite.__version__":
			if "suite" not in apps or suite_version is None:
				raise NotInstalled(path)
			return suite_version
		if path == "crm.leads.CrmLeads":
			return CrmLeads
		module_path, _dot, name = path.rpartition(".")
		if module_path.partition(".")[0] not in apps:
			raise NotInstalled(path)
		return getattr(importlib.import_module(module_path), name)

	return SimpleNamespace(
		conf={"sdk_enabled_apps": ["crm", "corecore_suite"]},
		session=SimpleNamespace(user=user),
		get_installed_apps=lambda **_kw: list(apps),
		get_hooks=lambda hook, app_name=None: hooks.get(app_name, []) if hook == "sdk_modules" else [],
		get_attr=get_attr,
		get_roles=lambda member: ["System Manager"] if member == MANAGER else ["Employee"],
		AppNotInstalledError=NotInstalled,
	)


CORE = ["frappe", "platform_core", "crm"]


def status_on(site):
	with patch.dict(sys.modules, {"frappe": site}):
		return Registry.current().check_permission(MODULE, connector.STATUS_ACTION)()


class TestSu03InstallAndUninstall(unittest.TestCase):
	def test_su_03_a_install_adds_and_uninstall_removes_the_connector(self):
		installed = tenant([*CORE, "suite", "corecore_suite"], suite_version="0.1.0")
		with patch.dict(sys.modules, {"frappe": installed}):
			registry = Registry.current()
			self.assertIn(MODULE, [f"{entry.app}.{entry.name}" for entry in registry.catalog()])
			choice = choose_provider(registry, connector.STATUS_ACTION, connector.CONNECTOR_RANGE)
			self.assertEqual(choice.module, MODULE)
		self.assertEqual(status_on(installed)["available"], True)

		removed = tenant([*CORE, "suite"], suite_version="0.1.0")
		with patch.dict(sys.modules, {"frappe": removed}):
			registry = Registry.current()
			choice = choose_provider(registry, connector.STATUS_ACTION, connector.CONNECTOR_RANGE)
			self.assertEqual((choice.available, choice.reason), (False, NO_PROVIDER))
			with self.assertRaises(PermissionError):
				registry.check_permission(MODULE, connector.STATUS_ACTION)
			self.assertEqual(registry.check_permission("crm.leads", "list_leads")(), ["LEAD-0001"])

	def test_su_03_a_the_app_needs_only_the_core(self):
		hooks = importlib.import_module("corecore_suite.hooks")
		self.assertEqual(hooks.required_apps, ["frappe", "platform_core"])
		# A module-level import would make the core need the app. A lazy import inside a function does not.
		for path in (REPO / "apps" / "platform_core").rglob("*.py"):
			for node in ast.parse(path.read_text(encoding="utf-8")).body:
				names = [alias.name for alias in getattr(node, "names", [])] if isinstance(node, ast.Import) else []
				names += [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
				for name in names:
					self.assertNotIn(name.split(".")[0], {"suite", "corecore_suite"}, f"{path} imports {name}")


class TestSu03WithoutSuite(unittest.TestCase):
	def test_su_03_b_core_starts_and_connector_says_unavailable(self):
		status = status_on(tenant([*CORE, "corecore_suite"]))
		self.assertEqual((status["available"], status["reason"]), (False, connector.SUITE_NOT_INSTALLED))
		self.assertIsNone(status["installed_version"])

	def test_su_03_b_two_companies_see_their_own_suite(self):
		with_suite = tenant([*CORE, "suite", "corecore_suite"], suite_version="0.1.0")
		old_suite = tenant([*CORE, "suite", "corecore_suite"], suite_version="0.2.0-dev")
		self.assertEqual(status_on(with_suite)["installed_version"], "0.1.0")
		status = status_on(old_suite)
		self.assertEqual((status["available"], status["reason"]), (False, connector.SUITE_VERSION_UNSUPPORTED))

	def test_su_03_b_member_and_guest_are_refused(self):
		for user in (MEMBER, "Guest"):
			with self.subTest(user=user), self.assertRaises(PermissionError):
				status_on(tenant([*CORE, "suite", "corecore_suite"], suite_version="0.1.0", user=user))


if __name__ == "__main__":
	unittest.main()
