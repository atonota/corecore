# SPDX-License-Identifier: MIT
"""CC-73: only the company administrator changes the company settings.

The tests drive the real PLT Tenant Settings controller the way the REST update does:
load the single record, apply the request body, then save. The save runs the controller
hooks in Frappe's order (before_validate, validate, on_update).

The stand-in save does not run Frappe's DocPerm check on purpose. The controller must
check the "Tenant Admin" role itself before it writes, even if a role permission is widened.

Each test builds its own temporary site provider with two sites, "site-a" and "site-b".
Each site has its own settings store. No live site is created.
The administrator example (CC-73-A) and the member example (CC-73-B) share no data.
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
CONTROLLER = PACKAGE / "shell" / "doctype" / "plt_tenant_settings" / "plt_tenant_settings.py"
SETTINGS = "PLT Tenant Settings"

ADMIN = "cc73-admin@example.test"
MEMBER = "cc73-member@example.test"
START = {
	"language": "tr",
	"time_zone": "Europe/Istanbul",
	"date_format": "dd.mm.yyyy",
	"time_format": "HH:mm",
	"number_format": "#.###,##",
	"session_expiry": "01:00",
}


class _ThrownError(Exception):
	pass


class _PermissionError(_ThrownError):
	pass


class _ValidationError(_ThrownError):
	pass


class _Document:
	"""The parts of frappe.model.document.Document that a single settings save uses."""

	doctype = SETTINGS

	def __init__(self):
		self.flags = SimpleNamespace()

	def get(self, field, default=None):
		return self.__dict__.get(field, default)

	def set(self, field, field_value):
		self.__dict__[field] = field_value

	def update(self, values: dict):
		for field, field_value in values.items():
			self.set(field, field_value)

	def load_from_db(self):
		import frappe

		self.update(frappe.db.get_singles_dict(SETTINGS))
		return self

	def save(self):
		import frappe

		for hook in ("before_validate", "validate"):
			method = getattr(self, hook, None)
			if method:
				method()
		frappe.db.set_single_value(
			SETTINGS, {field: self.get(field) for field in START} | {"email_domain": "", "email_account": ""}
		)
		self.on_update()


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _Database:
	"""One site's database: its own singles, defaults and language list."""

	def __init__(self):
		self.singles = {"System Settings": dict(START), SETTINGS: dict(START)}
		self.defaults = dict(START)
		self.languages = {"tr", "en", "en-GB"}
		self.writes: list[str] = []

	def get_singles_dict(self, doctype):
		return dict(self.singles.get(doctype, {}))

	def set_single_value(self, doctype, values):
		self.writes.append(doctype)
		self.singles.setdefault(doctype, {}).update(values)

	def set_default(self, key, default_value, parent="__default"):
		self.defaults[key] = default_value

	def exists(self, doctype, name=None):
		if doctype == "Language":
			return name if name in self.languages else None
		return None

	def get_value(self, *args, **kwargs):
		return None


class _Site:
	"""One temporary site. It has its own database and its own users."""

	def __init__(self, name: str):
		self.name = name
		self.db = _Database()
		self.roles = {ADMIN: ["Tenant Admin"], MEMBER: ["Site Member"]}
		self.default_language = "tr"

	def frappe(self, user: str) -> types.ModuleType:
		def throw(message, exc=_ValidationError):
			raise exc(message)

		return _module(
			"frappe",
			_=lambda text, context=None: text,
			throw=throw,
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
			db=self.db,
			session=SimpleNamespace(user=user),
			get_roles=lambda name=None: list(self.roles.get(name or user, [])),
			get_all=lambda *args, **kwargs: [],
			local=SimpleNamespace(system_settings=None),
		)

	def set_default_language(self, language):
		self.default_language = language

	def language(self) -> str:
		return self.db.singles["System Settings"]["language"]


class TemporarySiteProvider:
	"""Builds throwaway sites. Every test gets a new provider, so examples never mix."""

	def __init__(self):
		self.sites = {name: _Site(name) for name in ("site-a", "site-b")}
		self.controller = self._load_controller()

	def _load_controller(self):
		stand_ins = {
			"frappe": _module("frappe", _=lambda text, context=None: text),
			"frappe.core": _module("frappe.core"),
			"frappe.core.doctype": _module("frappe.core.doctype"),
			"frappe.core.doctype.system_settings": _module("frappe.core.doctype.system_settings"),
			"frappe.core.doctype.system_settings.system_settings": _module(
				"frappe.core.doctype.system_settings.system_settings",
				clear_system_settings_cache=lambda: None,
			),
			"frappe.model": _module("frappe.model"),
			"frappe.model.document": _module("frappe.model.document", Document=_Document),
			"frappe.translate": _module("frappe.translate", set_default_language=lambda language: None),
			"platform_core.shell.cache": _module(
				"platform_core.shell.cache", invalidate_permissions=lambda: None
			),
		}
		with patch.dict(sys.modules, stand_ins):
			spec = importlib.util.spec_from_file_location("cc73_plt_tenant_settings", CONTROLLER)
			module = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(module)
		return module

	def update_settings(self, site_name: str, user: str, body: dict):
		"""One REST update of the single settings record on one site, as `user`."""
		site = self.sites[site_name]
		fake_frappe = site.frappe(user)
		with (
			patch.dict(sys.modules, {"frappe": fake_frappe}),
			patch.object(self.controller, "frappe", fake_frappe),
			patch.object(self.controller, "set_default_language", site.set_default_language),
		):
			doc = self.controller.PLTTenantSettings()
			doc.load_from_db()
			doc.update(body)
			doc.save()
			return doc


class CompanySettingsAccessTest(unittest.TestCase):
	def setUp(self):
		self.provider = TemporarySiteProvider()

	def test_cc_73_a_admin_language_change_changes_only_that_site(self):
		"""CC-73-A: the administrator changes the language. Only that site's language changes."""
		self.provider.update_settings("site-a", ADMIN, {"language": "en-GB"})

		site_a = self.provider.sites["site-a"]
		site_b = self.provider.sites["site-b"]
		self.assertEqual(site_a.language(), "en-GB")
		self.assertEqual(site_a.db.defaults["language"], "en-GB")
		self.assertEqual(site_a.default_language, "en-GB")
		self.assertEqual(site_b.language(), "tr")
		self.assertEqual(site_b.db.defaults["language"], "tr")
		self.assertEqual(site_b.default_language, "tr")
		self.assertEqual(site_b.db.writes, [])

	def test_cc_73_b_member_same_request_keeps_old_language(self):
		"""CC-73-B: a member sends the same request. The role check refuses it before any write."""
		with self.assertRaises(_PermissionError):
			self.provider.update_settings("site-a", MEMBER, {"language": "en-GB"})

		site_a = self.provider.sites["site-a"]
		self.assertEqual(site_a.language(), "tr")
		self.assertEqual(site_a.db.singles[SETTINGS]["language"], "tr")
		self.assertEqual(site_a.db.defaults["language"], "tr")
		self.assertEqual(site_a.default_language, "tr")
		self.assertEqual(site_a.db.writes, [])

	def test_editable_fields_are_declared_and_only_they_reach_system_settings(self):
		"""Only the declared editable fields are written to System Settings."""
		self.assertEqual(
			self.provider.controller.EDITABLE_FIELDS,
			("language", "time_zone", "date_format", "time_format", "number_format", "session_expiry"),
		)
		self.provider.update_settings("site-a", ADMIN, {"language": "en-GB", "enable_mcp": 1})
		self.assertNotIn("enable_mcp", self.provider.sites["site-a"].db.singles["System Settings"])


if __name__ == "__main__":
	unittest.main()
