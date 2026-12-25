# SPDX-License-Identifier: MIT
"""CC-64: a module upgrade can be run again safely.

A module declares its version upgrades in the `app_module_upgrades` hook. The key is the
version the upgrade leads to, for example `{"2": "notlar.upgrades.move_title_and_price"}`.
The core writes one record per module and version. An upgrade with a record does not run again.

Each test builds its own site: its own config, its own lock folder, its own database and its own
module records. "The upgrade from version 1 to 2" and "the same upgrade again" share nothing.
The fake database stands in for the site's MariaDB: a write stays private until commit.
The "notlar" module lives only in this test. The core gets no business model.
"""

import tempfile
from contextlib import ExitStack
from inspect import unwrap
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import run_module_upgrade
from platform_core.shell import app_modules

MODULE = "notlar"
LEDGER_PARENT = "__app_module_upgrade"


class _Database:
	"""Committed rows and the rows of the open transaction."""

	def __init__(self):
		self.committed: dict[str, list[dict]] = {"DefaultValue": []}
		self.pending: dict[str, list[dict]] = {}

	def get_value(self, doctype, filters, fieldname="name", for_update=False):
		if doctype == "DocType" and filters == "DefaultValue" and for_update:
			return "DefaultValue"
		rows = [*self.committed.get(doctype, []), *self.pending.get(doctype, [])]
		for row in rows:
			if all(row.get(field) == expected for field, expected in filters.items()):
				return row.get(fieldname, row.get("defkey"))
		return None

	def commit(self):
		for doctype, rows in self.pending.items():
			self.committed.setdefault(doctype, []).extend(rows)
		self.pending = {}

	def rollback(self):
		self.pending = {}


class _Doc:
	def __init__(self, database: _Database, values: dict):
		self._database = database
		self._values = values

	def db_insert(self):
		self._database.pending.setdefault(self._values["doctype"], []).append(dict(self._values))
		return self


class _Site:
	"""One isolated site with the module "notlar" at version 1 and one stored note."""

	def __init__(self, test: TestCase):
		self.db = _Database()
		self.config: dict = {}
		# Version 1 keeps the title in "baslik" and whole prices. Version 2 uses "title" and hundredths.
		self.notes = [{"name": "NOT-0001", "baslik": "Toplantı", "price": 12}]
		self.upgrade_runs = 0
		folder = tempfile.TemporaryDirectory()
		test.addCleanup(folder.cleanup)
		self.site_path = folder.name
		Path(self.site_path, "locks").mkdir()

		def move_title_and_price():
			self.upgrade_runs += 1
			for note in self.notes:
				if "baslik" in note:
					note["title"] = note.pop("baslik")
				note["price"] = note["price"] * 100

		move_title_and_price.__module__ = f"{MODULE}.upgrades"
		self.functions = {f"{MODULE}.upgrades.move_title_and_price": move_title_and_price}

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_upgrades" and app_name == MODULE:
			return {"2": [f"{MODULE}.upgrades.move_title_and_price"]}
		return {}

	def patch_globals(self, stack: ExitStack) -> None:
		enter = stack.enter_context
		enter(patch("platform_core.api.app_modules.require_session"))
		enter(patch("platform_core.shell.app_modules.frappe.only_for"))
		enter(patch.object(frappe, "db", self.db))
		enter(patch.object(frappe, "get_site_config", return_value=self.config))
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_doc",
				side_effect=lambda values: _Doc(self.db, values),
			)
		)
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps",
				return_value=["frappe", "platform_core", MODULE],
			)
		)
		enter(patch("platform_core.shell.app_modules._", lambda message, **kwargs: message))
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda *args, **kwargs: self.hooks(*args, **kwargs),
			)
		)
		enter(patch("platform_core.shell.app_modules.frappe.get_attr", side_effect=self.functions.__getitem__))
		saved = {name: getattr(frappe.local, name, None) for name in ("conf", "flags", "session", "site_path")}
		stack.callback(lambda: [setattr(frappe.local, name, previous) for name, previous in saved.items()])

	def request(self, **kwargs):
		frappe.local.conf = frappe._dict(self.config)
		frappe.local.flags = frappe._dict(mute_messages=True)
		frappe.local.session = frappe._dict(user="admin@example.com")
		frappe.local.site_path = self.site_path
		return unwrap(run_module_upgrade)(**kwargs)

	def ledger(self) -> list[dict]:
		return [row for row in self.db.committed["DefaultValue"] if row["parent"] == LEDGER_PARENT]


class TestRepeatModuleUpgrade(TestCase):
	def setUp(self):
		self.site = _Site(self)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.site.patch_globals(self.stack)

	def test_cc_64_a_upgrade_from_version_1_to_2_moves_the_field_once(self):
		"""CC-64-A: the upgrade from version 1 to 2 runs. The sample field moves once."""
		response = self.site.request(module=MODULE)

		self.assertEqual(response, {"module": MODULE, "upgrades": [{"version": "2", "status": "ran"}]})
		self.assertEqual(self.site.upgrade_runs, 1)
		self.assertEqual(self.site.notes, [{"name": "NOT-0001", "title": "Toplantı", "price": 1200}])
		# The record carries the module and the version.
		self.assertEqual(len(self.site.ledger()), 1)
		self.assertEqual(self.site.ledger()[0]["defkey"], f"{MODULE}:2")

	def test_cc_64_b_the_same_upgrade_again_does_not_convert_the_value_twice(self):
		"""CC-64-B: the same upgrade is called again. The value is not converted a second time."""
		self.site.request(module=MODULE)
		response = self.site.request(module=MODULE)

		self.assertEqual(response, {"module": MODULE, "upgrades": [{"version": "2", "status": "skipped"}]})
		self.assertEqual(self.site.upgrade_runs, 1)
		self.assertEqual(self.site.notes, [{"name": "NOT-0001", "title": "Toplantı", "price": 1200}])
		self.assertEqual(len(self.site.ledger()), 1)


class TestModuleUpgradeRules(TestCase):
	def setUp(self):
		self.site = _Site(self)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.site.patch_globals(self.stack)

	def test_upgrades_run_in_version_order(self):
		order: list[str] = []
		for version in ("10", "2", "3.1"):

			def step(version=version):
				order.append(version)

			step.__module__ = f"{MODULE}.upgrades"
			self.site.functions[f"{MODULE}.upgrades.v{version}"] = step
		self.site.hooks = lambda hook, app_name=None: {
			"10": f"{MODULE}.upgrades.v10",
			"2": f"{MODULE}.upgrades.v2",
			"3.1": f"{MODULE}.upgrades.v3.1",
		}
		response = self.site.request(module=MODULE)
		self.assertEqual(order, ["2", "3.1", "10"])
		self.assertEqual([upgrade["version"] for upgrade in response["upgrades"]], ["2", "3.1", "10"])

	def test_failed_upgrade_writes_no_record_and_runs_again(self):
		def broken():
			raise RuntimeError("The worker stopped in the middle of the upgrade.")

		broken.__module__ = f"{MODULE}.upgrades"
		original = self.site.functions[f"{MODULE}.upgrades.move_title_and_price"]
		self.site.functions[f"{MODULE}.upgrades.move_title_and_price"] = broken
		with self.assertRaises(RuntimeError):
			self.site.request(module=MODULE)
		self.assertEqual(self.site.ledger(), [])

		self.site.functions[f"{MODULE}.upgrades.move_title_and_price"] = original
		self.assertEqual(self.site.request(module=MODULE)["upgrades"][0]["status"], "ran")
		self.assertEqual(len(self.site.ledger()), 1)

	def test_upgrade_record_is_separate_from_the_setup_record(self):
		self.site.db.committed["DefaultValue"].append(
			{"parent": "__app_module_setup", "defkey": f"{MODULE}:2", "defvalue": "done"}
		)
		self.assertEqual(self.site.request(module=MODULE)["upgrades"][0]["status"], "ran")

	def test_invalid_version_and_foreign_function_are_refused(self):
		for declared in ({"iki": f"{MODULE}.upgrades.move_title_and_price"}, {"2": "etiket.upgrades.move_title_and_price"}):
			self.site.hooks = lambda hook, app_name=None, declared=declared: declared
			with self.subTest(declared=declared), self.assertRaises(frappe.PermissionError):
				self.site.request(module=MODULE)
		self.assertEqual(self.site.upgrade_runs, 0)

	def test_closed_core_and_unknown_modules_are_refused(self):
		self.site.config["closed_app_modules"] = [MODULE]
		for module in (MODULE, "platform_core", "frappe", "yok"):
			with self.subTest(module=module), self.assertRaises(frappe.PermissionError):
				self.site.request(module=module)
		self.assertEqual(self.site.upgrade_runs, 0)

	def test_user_without_system_manager_role_is_refused(self):
		with patch("platform_core.shell.app_modules.frappe.only_for", side_effect=frappe.PermissionError):
			with self.assertRaises(frappe.PermissionError):
				self.site.request(module=MODULE)
		self.assertEqual(self.site.upgrade_runs, 0)

	def test_endpoint_registration(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[run_module_upgrade], ["POST"])
		with self.assertRaises(TypeError):
			app_modules.ModuleUpgrade(None)
