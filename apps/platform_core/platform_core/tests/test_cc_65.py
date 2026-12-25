# SPDX-License-Identifier: MIT
"""CC-65: a failed module upgrade is rolled back as a whole.

A module upgrade changes the module's own rows and the core then writes the version record.
Both land in one transaction. When the upgrade stops, no row and no version record changes.
Module code often calls frappe.db.commit() after each row. While the module code runs, the core
turns that call into a no-op, as Frappe does for document hooks. Only the core commits.

Each test builds its own site: its own config, its own lock folder, its own database and its own
module rows. "A successful sample data conversion" and "a stop on the second row" share nothing.
The fake database stands in for the site's MariaDB. A write stays private until commit, and
commit does nothing while transaction control is turned off, as in frappe.database.Database.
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

MODULE = "notlar"
LEDGER_PARENT = "__app_module_upgrade"
NOTE = "Not"


class _Database:
	"""Committed rows and the changes of the open transaction."""

	def __init__(self, notes: dict[str, dict]):
		self._disable_transaction_control = 0
		self.commit_calls = 0
		self.committed_notes = notes
		self.committed_ledger: list[dict] = []
		self.pending_notes: dict[str, dict] = {}
		self.pending_ledger: list[dict] = []

	def get_value(self, doctype, filters, fieldname="name", for_update=False):
		if doctype == "DocType" and filters == "DefaultValue" and for_update:
			return "DefaultValue"
		if doctype == NOTE:
			row = {**self.committed_notes[filters], **self.pending_notes.get(filters, {})}
			return row.get(fieldname)
		for row in (*self.committed_ledger, *self.pending_ledger):
			if all(row.get(field) == expected for field, expected in filters.items()):
				return row.get(fieldname, row.get("defkey"))
		return None

	def set_value(self, doctype, name, fieldname, new_value):
		self.pending_notes.setdefault(name, {})[fieldname] = new_value

	def commit(self):
		self.commit_calls += 1
		if self._disable_transaction_control:
			return
		for name, changes in self.pending_notes.items():
			self.committed_notes[name] = {**self.committed_notes[name], **changes}
		self.committed_ledger.extend(self.pending_ledger)
		self.pending_notes = {}
		self.pending_ledger = []

	def rollback(self):
		if self._disable_transaction_control:
			return
		self.pending_notes = {}
		self.pending_ledger = []


class _Doc:
	def __init__(self, database: _Database, values: dict):
		self._database = database
		self._values = values

	def db_insert(self):
		self._database.pending_ledger.append(dict(self._values))
		return self


class _Site:
	"""One isolated site with the module "notlar" at version 1 and two stored notes."""

	def __init__(self, test: TestCase, stop_on_second_row: bool):
		# Version 1 keeps whole prices. Version 2 keeps prices in hundredths.
		self.db = _Database({"NOT-0001": {"price": 12}, "NOT-0002": {"price": 30}})
		self.config: dict = {}
		folder = tempfile.TemporaryDirectory()
		test.addCleanup(folder.cleanup)
		self.site_path = folder.name
		Path(self.site_path, "locks").mkdir()

		def prices_to_hundredths():
			# The module commits after each row, as many Frappe patches do.
			for row_number, name in enumerate(("NOT-0001", "NOT-0002"), start=1):
				if stop_on_second_row and row_number == 2:
					raise RuntimeError("The upgrade stopped on the second row.")
				price = frappe.db.get_value(NOTE, name, "price")
				frappe.db.set_value(NOTE, name, "price", price * 100)
				frappe.db.commit()

		prices_to_hundredths.__module__ = f"{MODULE}.upgrades"
		self.functions = {f"{MODULE}.upgrades.prices_to_hundredths": prices_to_hundredths}

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_upgrades" and app_name == MODULE:
			return {"2": [f"{MODULE}.upgrades.prices_to_hundredths"]}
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

	def committed_versions(self) -> list[str]:
		return [row["defkey"] for row in self.db.committed_ledger if row["parent"] == LEDGER_PARENT]


class TestFailedModuleUpgradeRollsBack(TestCase):
	def open_site(self, stop_on_second_row: bool) -> _Site:
		site = _Site(self, stop_on_second_row)
		stack = ExitStack()
		self.addCleanup(stack.close)
		site.patch_globals(stack)
		return site

	def test_cc_65_a_successful_sample_conversion_shows_new_version_and_values_together(self):
		"""CC-65-A: the sample conversion succeeds. The new version and the new values appear together."""
		site = self.open_site(stop_on_second_row=False)

		response = site.request(module=MODULE)

		self.assertEqual(response, {"module": MODULE, "upgrades": [{"version": "2", "status": "ran"}]})
		self.assertEqual(site.db.committed_notes, {"NOT-0001": {"price": 1200}, "NOT-0002": {"price": 3000}})
		self.assertEqual(site.committed_versions(), [f"{MODULE}:2"])
		# The module asked for two commits. Only the core's single commit stored the work.
		self.assertEqual(site.db.commit_calls, 3)
		self.assertEqual(site.db._disable_transaction_control, 0)

	def test_cc_65_b_stop_on_second_row_keeps_first_row_and_version_unchanged(self):
		"""CC-65-B: the upgrade stops on the second row. The first row and the version stay as before."""
		site = self.open_site(stop_on_second_row=True)

		with self.assertRaises(RuntimeError):
			site.request(module=MODULE)

		self.assertEqual(site.db.committed_notes, {"NOT-0001": {"price": 12}, "NOT-0002": {"price": 30}})
		self.assertEqual(site.committed_versions(), [])
		self.assertEqual(site.db.pending_notes, {})
		self.assertEqual(site.db.pending_ledger, [])
		# The core gives transaction control back, so later requests can commit again.
		self.assertEqual(site.db._disable_transaction_control, 0)
