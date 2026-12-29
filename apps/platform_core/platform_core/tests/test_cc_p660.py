# SPDX-License-Identifier: MIT
"""CC-P660: the optional Frappe HR (HRMS) profile and its Shift Assignment capability.

Expected behaviour comes from task CC-P660 (Utopia HYB-HR01):

- CC-P660-A: Frappe HR and HRMS are one app (`hrms`). The version-16 package installs with
  ERPNext on its own site through the optional `hrms_bridge` app. When the profile is installed,
  compatible and licensed, the Shift Assignment capability is listed to a user who may read it.
- CC-P660-B: on a site without HRMS, CRM and membership keep working. The core never needs
  ERPNext or HRMS.

The tests enter through the SDK path that `platform_core.api.app_modules.call_action` uses:
`Registry.current()` reads the real `hrms_bridge/hooks.py` declaration, then
`check_permission` runs the module action as the session user. Frappe is a local stand-in for
one tenant site; each tenant builds its own stand-in. No real HRMS or network is used.
"""

import ast
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
BRIDGE_APP = REPO / "apps" / "hrms_bridge"
if str(BRIDGE_APP) not in sys.path:
	sys.path.insert(0, str(BRIDGE_APP))

from platform_core.sdk import Module, Registry  # noqa: E402
from platform_core.sdk.capabilities import NO_PROVIDER, provider_for  # noqa: E402

GPL = "GNU General Public License (v3)"
PROFILE_MODULE = "hrms_bridge.hr_profile"


class FakeThrow(Exception):
	pass


class CrmLeads(Module):
	"""Fake CRM module of the tenant without HRMS. Any signed-in member may list leads."""

	actions = ("list_leads",)

	def permitted(self, action):
		return SITE["current"].session.user != "Guest"

	def list_leads(self):
		return ["LEAD-0001"]


SITE: dict = {}
CRM_HOOKS = [{"name": "leads", "version": "1.0.0", "actions": ["list_leads"],
	"module_class": "crm.leads.CrmLeads"}]


def tenant(apps, *, versions=None, licenses=None, doctypes=(), readers=None, user="hr.user@ornek.test"):
	"""One company site: installed apps, upstream versions, licences, DocTypes and readers."""
	versions = versions or {}
	licenses = licenses or {}
	readers = readers or {}

	def get_hooks(hook, app_name=None):
		if app_name == "hrms_bridge":
			declared = getattr(importlib.import_module("hrms_bridge.hooks"), hook, None)
			return [] if declared is None else (declared if isinstance(declared, list) else [declared])
		if hook == "sdk_modules" and app_name == "crm":
			return CRM_HOOKS
		if hook == "app_license" and app_name in licenses:
			return [licenses[app_name]]
		return []

	def get_attr(path):
		app, _dot, attribute = path.partition(".")
		if attribute == "__version__":
			if app not in versions:
				raise ImportError(app)
			return versions[app]
		if path == "crm.leads.CrmLeads":
			return CrmLeads
		module_path, _dot, name = path.rpartition(".")
		return getattr(importlib.import_module(module_path), name)

	def throw(message, exc=None):
		raise FakeThrow(message)

	site = SimpleNamespace(
		conf={"sdk_enabled_apps": [app for app in apps if app not in {"frappe", "platform_core"}]},
		session=SimpleNamespace(user=user),
		get_installed_apps=lambda: list(apps),
		get_hooks=get_hooks,
		get_attr=get_attr,
		db=SimpleNamespace(exists=lambda doctype_type, name: doctype_type == "DocType" and name in doctypes),
		has_permission=lambda doctype, ptype="read", **_options: site.session.user in readers.get(doctype, ()),
		throw=throw,
		ValidationError=FakeThrow,
	)
	# The stand-in returns message sources untranslated, like `frappe._` outside a site.
	vars(site)["_"] = str
	return site


def hr_site(**overrides):
	options = {
		"versions": {"hrms": "16.4.2", "erpnext": "16.6.0"},
		"licenses": {"hrms": GPL, "erpnext": GPL},
		"doctypes": ("Shift Assignment",),
		"readers": {"Shift Assignment": ("hr.user@ornek.test",)},
	}
	options.update(overrides)
	return tenant(["frappe", "erpnext", "hrms", "platform_core", "hrms_bridge"], **options)


def call_module(site, module, action):
	"""Run one module action as `call_action` does: registry, permission check, then the method."""
	SITE["current"] = site
	with patch.dict("sys.modules", {"frappe": site}):
		return Registry.current().check_permission(module, action)()


class TestHrProfileListsShiftAssignment(unittest.TestCase):
	"""CC-P660-A."""

	def test_cc_p660_a_installed_profile_lists_shift_assignment(self):
		site = hr_site()
		SITE["current"] = site
		with patch.dict("sys.modules", {"frappe": site}):
			catalog = Registry.current().catalog()
			choice = provider_for("capabilities", ">=1.0.0,<2.0.0")
		self.assertEqual([f"{entry.app}.{entry.name}" for entry in catalog], [PROFILE_MODULE])
		self.assertEqual(choice.module, PROFILE_MODULE)

		reply = call_module(site, PROFILE_MODULE, "capabilities")
		self.assertTrue(reply["compatible"])
		self.assertEqual(reply["capabilities"], [{"id": "shift_assignment", "doctype": "Shift Assignment", "app": "hrms"}])
		hrms = next(entry for entry in reply["apps"] if entry["app"] == "hrms")
		self.assertEqual(hrms["installed_version"], "16.4.2")
		self.assertEqual(hrms["supported_range"], ">=16.0.0,<17.0.0")
		self.assertEqual(hrms["license"], GPL)
		self.assertTrue(hrms["license_accepted"])

	def test_cc_p660_a_unpermitted_role_and_guest_see_no_capability(self):
		reply = call_module(hr_site(), PROFILE_MODULE, "capabilities")
		self.assertEqual(len(reply["capabilities"]), 1)
		unpermitted = hr_site()
		unpermitted.session.user = "sales.user@ornek.test"
		self.assertEqual(call_module(unpermitted, PROFILE_MODULE, "capabilities")["capabilities"], [])
		guest = hr_site()
		guest.session.user = "Guest"
		with self.assertRaises(PermissionError):
			call_module(guest, PROFILE_MODULE, "capabilities")

	def test_cc_p660_a_missing_doctype_or_incompatible_profile_lists_nothing(self):
		self.assertEqual(call_module(hr_site(doctypes=()), PROFILE_MODULE, "capabilities")["capabilities"], [])
		for versions, licenses in [
			({"hrms": "15.40.0", "erpnext": "16.6.0"}, {"hrms": GPL, "erpnext": GPL}),
			({"hrms": "17.0.0", "erpnext": "16.6.0"}, {"hrms": GPL, "erpnext": GPL}),
			({"erpnext": "16.6.0"}, {"hrms": GPL, "erpnext": GPL}),
			({"hrms": "16.4.2", "erpnext": "16.6.0"}, {"hrms": "Proprietary", "erpnext": GPL}),
		]:
			with self.subTest(versions=versions, licenses=licenses):
				site = hr_site(versions=versions, licenses=licenses)
				reply = call_module(site, PROFILE_MODULE, "capabilities")
				self.assertFalse(reply["compatible"])
				self.assertEqual(reply["capabilities"], [])
				from hrms_bridge.profile import refuse_incompatible_profile

				with patch.dict("sys.modules", {"frappe": site}), self.assertRaises(FakeThrow):
					refuse_incompatible_profile()

	def test_cc_p660_a_compatible_profile_installs(self):
		from hrms_bridge.profile import refuse_incompatible_profile

		with patch.dict("sys.modules", {"frappe": hr_site()}):
			self.assertIsNone(refuse_incompatible_profile())

	def test_cc_p660_a_only_the_bridge_requires_hrms_and_erpnext(self):
		hooks = importlib.import_module("hrms_bridge.hooks")
		self.assertEqual(hooks.required_apps, ["frappe", "erpnext", "hrms", "platform_core"])
		self.assertEqual(hooks.before_install, "hrms_bridge.profile.refuse_incompatible_profile")


class TestSiteWithoutHrmsKeepsCrmAndMembership(unittest.TestCase):
	"""CC-P660-B."""

	def test_cc_p660_b_crm_works_and_profile_is_absent_without_hrms(self):
		site = tenant(["frappe", "platform_core", "crm"], user="member@ornek.test")
		SITE["current"] = site
		with patch.dict("sys.modules", {"frappe": site}):
			registry = Registry.current()
			choice = provider_for("capabilities", ">=1.0.0,<2.0.0")
			with self.assertRaises(PermissionError):
				registry.check_permission(PROFILE_MODULE, "capabilities")
		self.assertEqual([f"{entry.app}.{entry.name}" for entry in registry.catalog()], ["crm.leads"])
		self.assertEqual(choice.reason, NO_PROVIDER)
		self.assertEqual(call_module(site, "crm.leads", "list_leads"), ["LEAD-0001"])

	def test_cc_p660_b_core_needs_neither_erpnext_nor_hrms(self):
		core = REPO / "apps" / "platform_core" / "platform_core"
		hooks = ast.parse((core / "hooks.py").read_text(encoding="utf-8"))
		for node in ast.walk(hooks):
			if isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "required_apps" for target in node.targets):
				self.assertFalse({"erpnext", "hrms"} & set(ast.literal_eval(node.value)))
		# Membership and identity code must load on a site without the HR profile.
		for path in [core / "identity" / "site_membership.py", core / "sdk" / "__init__.py", core / "sdk" / "capabilities.py"]:
			tree = ast.parse(path.read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else (
					[node.module or ""] if isinstance(node, ast.ImportFrom) else []
				)
				for name in names:
					self.assertNotIn(name.split(".")[0], {"erpnext", "hrms", "hrms_bridge"}, f"{path} imports {name}")


if __name__ == "__main__":
	unittest.main()
