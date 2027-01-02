# SPDX-License-Identifier: MIT
"""CC-63: a site owner sees the effect of a module before removing it.

The preview counts the doctypes of the module and their records. It only reads.
Each test builds its own site, so "two doctypes and seven records" and "cancel the preview"
share nothing. The "kitap" and "etiket" modules live only in this test. The core gets no business model.
"""

from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import call, preview_module_removal

CLOSED_KEY = "closed_app_modules"


class _Database:
	"""The site database of one test site. Every write is recorded, so a test can show there is none."""

	def __init__(self, tables: dict[str, list[dict]]):
		self.tables = tables
		self.writes: list[str] = []

	def count(self, doctype, filters=None, *args, **kwargs):
		if filters:
			raise AssertionError("The preview counts every record of a doctype.")
		return len(self.tables[doctype])

	def __getattr__(self, name):
		def write(*args, **kwargs):
			self.writes.append(name)

		if name in {"sql", "set_value", "delete", "insert", "commit", "set_single_value", "truncate"}:
			return write
		raise AttributeError(name)


class _Site:
	"""One isolated test site. "kitap" owns two doctypes with seven records, "etiket" owns one."""

	def __init__(self, roles=("System Manager",), closed=()):
		self.roles = list(roles)
		self.config: dict = {CLOSED_KEY: list(closed)} if closed else {}
		self.config_writes: list[tuple] = []
		self.handler_calls: list[str] = []
		self.module_defs = [
			{"name": "Kitap", "app_name": "kitap"},
			{"name": "Kitap Ayar", "app_name": "kitap"},
			{"name": "Etiket", "app_name": "etiket"},
		]
		self.doctypes = [
			{"name": "Kitap Kaydi", "module": "Kitap", "istable": 0, "issingle": 0, "is_virtual": 0},
			{"name": "Kitap Odunc", "module": "Kitap Ayar", "istable": 0, "issingle": 0, "is_virtual": 0},
			# A child table row belongs to its parent record. It is not counted twice.
			{"name": "Kitap Yazar", "module": "Kitap", "istable": 1, "issingle": 0, "is_virtual": 0},
			# A single doctype and a virtual doctype keep no record rows.
			{"name": "Kitap Ayarlari", "module": "Kitap Ayar", "istable": 0, "issingle": 1, "is_virtual": 0},
			{"name": "Kitap Rapor", "module": "Kitap", "istable": 0, "issingle": 0, "is_virtual": 1},
			{"name": "Etiket Kaydi", "module": "Etiket", "istable": 0, "issingle": 0, "is_virtual": 0},
		]
		self.db = _Database(
			{
				"Kitap Kaydi": [{"name": f"KITAP-000{n}"} for n in range(1, 5)],
				"Kitap Odunc": [{"name": f"ODUNC-000{n}"} for n in range(1, 4)],
				"Kitap Yazar": [{"name": f"YAZAR-000{n}"} for n in range(1, 10)],
				"Etiket Kaydi": [{"name": "ETIKET-0001"}],
			}
		)

		def list_books():
			self.handler_calls.append("list_books")
			return [row["name"] for row in self.db.tables["Kitap Kaydi"]]

		list_books.__module__ = "kitap.api"
		self.functions = {"kitap.api.list_books": list_books}
		self.whitelisted = list(self.functions.values())
		self.allowed_methods = {function: ["POST"] for function in self.whitelisted}

	def get_all(self, doctype, filters=None, pluck=None, order_by=None, **kwargs):
		rows = {"Module Def": self.module_defs, "DocType": self.doctypes}[doctype]
		for field, condition in (filters or {}).items():
			if isinstance(condition, list | tuple):
				operator, allowed = condition
				if operator != "in":
					raise AssertionError(f"Unexpected filter operator {operator!r}.")
				rows = [row for row in rows if row[field] in allowed]
			else:
				rows = [row for row in rows if row[field] == condition]
		rows = sorted(rows, key=lambda row: row["name"])
		return [row[pluck] for row in rows] if pluck else rows

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions" and app_name == "kitap":
			return {"list_books": ["kitap.api.list_books"]}
		return {}

	def update_site_config(self, key, new_value, validate=True):
		self.config_writes.append((key, new_value))
		self.config[key] = new_value

	def request(self, function, method="GET", **kwargs):
		"""One HTTP request of this site. The site config is read again for each request."""
		with ExitStack() as stack:
			enter = stack.enter_context
			enter(patch("platform_core.api.app_modules.require_session"))
			enter(patch.object(frappe.local, "conf", frappe._dict(self.config)))
			enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
			enter(patch.object(frappe.local, "session", frappe._dict(user="owner@example.com")))
			enter(patch.object(frappe.local, "request", SimpleNamespace(method=method), create=True))
			enter(patch.object(frappe.local, "db", self.db))
			enter(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", self.allowed_methods))
			enter(patch.object(frappe, "whitelisted", self.whitelisted))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_installed_apps",
					return_value=["frappe", "platform_core", "kitap", "etiket"],
				)
			)
			enter(patch("platform_core.shell.app_modules.frappe.get_all", side_effect=self.get_all))
			enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
			enter(patch("platform_core.api.app_modules._", lambda message, **kw: message))
			enter(patch("frappe._", lambda message, *args, **kw: message))
			enter(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_attr", side_effect=self.functions.__getitem__
				)
			)
			# The roles come from the server. The request cannot add one.
			enter(patch("platform_core.shell.app_modules.frappe.get_roles", return_value=self.roles))
			enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
			enter(
				patch(
					"platform_core.shell.app_modules.update_site_config", side_effect=self.update_site_config
				)
			)
			return unwrap(function)(**kwargs)


class TestModuleRemovalPreview(TestCase):
	def test_cc_63_a_preview_lists_two_doctypes_and_seven_records(self):
		"""CC-63-A: the preview of "kitap" lists two doctypes with seven records."""
		site = _Site()

		preview = site.request(preview_module_removal, module="kitap")

		self.assertEqual(
			preview,
			{
				"module": "kitap",
				"enabled": True,
				"read_only": True,
				"doctype_count": 2,
				"record_count": 7,
				"doctypes": [
					{"doctype": "Kitap Kaydi", "records": 4},
					{"doctype": "Kitap Odunc", "records": 3},
				],
				# MOD-07: no open module requires a capability of "kitap".
				"dependent_capabilities": [],
			},
		)
		# The preview only reads. It writes nothing in the database or in the site config.
		self.assertEqual(site.db.writes, [])
		self.assertEqual(site.config_writes, [])

	def test_cc_63_b_cancelled_preview_keeps_records_and_module_open(self):
		"""CC-63-B: the owner cancels after the preview. The records and the open module stay."""
		site = _Site()
		records_before = {doctype: list(rows) for doctype, rows in site.db.tables.items()}

		site.request(preview_module_removal, module="kitap")
		# The owner cancels: no removal request follows the preview.

		self.assertEqual(site.db.tables, records_before)
		self.assertEqual(site.db.writes, [])
		self.assertEqual(site.config_writes, [])
		self.assertNotIn(CLOSED_KEY, site.config)
		# The module is still open. Its action runs and returns every record.
		books = site.request(call, method="POST", module="kitap", action="list_books")
		self.assertEqual(books, ["KITAP-0001", "KITAP-0002", "KITAP-0003", "KITAP-0004"])
		# A second preview shows the same effect.
		self.assertEqual(site.request(preview_module_removal, module="kitap")["record_count"], 7)

	def test_preview_of_a_closed_module_keeps_it_closed(self):
		site = _Site(closed=["kitap"])

		preview = site.request(preview_module_removal, module="kitap")

		self.assertFalse(preview["enabled"])
		self.assertEqual(preview["record_count"], 7)
		self.assertEqual(site.config, {CLOSED_KEY: ["kitap"]})
		self.assertEqual(site.config_writes, [])

	def test_preview_counts_only_the_doctypes_of_the_module(self):
		site = _Site()

		preview = site.request(preview_module_removal, module="etiket")

		self.assertEqual(preview["doctypes"], [{"doctype": "Etiket Kaydi", "records": 1}])
		self.assertEqual((preview["doctype_count"], preview["record_count"]), (1, 1))

	def test_user_without_system_manager_role_is_refused(self):
		site = _Site(roles=["kitap.okuma"])

		with self.assertRaises(frappe.PermissionError):
			site.request(preview_module_removal, module="kitap")

	def test_core_and_unknown_modules_are_refused(self):
		for module in ("frappe", "platform_core", "yok", "", None, 3):
			with self.subTest(module=module):
				site = _Site()
				with self.assertRaises(frappe.PermissionError):
					site.request(preview_module_removal, module=module)
				self.assertEqual(site.db.writes, [])
