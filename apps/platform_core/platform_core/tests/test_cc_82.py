# SPDX-License-Identifier: MIT
"""CC-82: child table rows keep their identity when a member changes their order.

The tests call `platform_core.api.collection.reorder_rows`, the product entry point. The real
`row_order.reorder_rows`, `record_edit` checks and `version_check.check_version` code runs.
Only the Frappe services (session, database row, permission engine) are test doubles, so no site
is needed. Each example builds its own invented parent record; the examples share no data.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Modules that need a Frappe bench, a database driver or a third-party package."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	class ValidationError(Exception):
		pass

	class TimestampMismatchError(ValidationError):
		pass

	frappe = _module(
		"frappe",
		whitelist=decorator,
		has_permission=lambda kind, action, doc, user: kind == "User" and action == "read" and doc == user,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=ValidationError,
		TimestampMismatchError=TimestampMismatchError,
	)
	api = _module("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.model": _module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=None,
		),
		"platform_core.api": api,
		"platform_core.shell.http": _module("platform_core.shell.http", no_store=None, require_session=None),
		"platform_core.shell.collection": _module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
	}


def _load():
	names = (
		"platform_core.api.collection",
		"platform_core.shell.record_edit",
		"platform_core.shell.row_order",
		"platform_core.version_check",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


collection_api, record_edit, row_order, version_check = _load()

DOCTYPE = "CC82 Trial Order"
MEMBER = "cc82-member@example.test"


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""The parts of a Frappe Meta that the reorder reads. The member may write the `lines` table."""

	def __init__(self):
		self.name = DOCTYPE
		self.istable = 0
		self.fields = [
			Field(fieldname="title", fieldtype="Data", permlevel=0, read_only=0),
			Field(fieldname="lines", fieldtype="Table", options="CC82 Trial Line", permlevel=0, read_only=0),
		]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)


class FakeTable:
	"""One parent row and its child rows. The clock moves forward on every save."""

	def __init__(self, name: str, lines: list[dict]):
		self.name = name
		self.lines = [dict(line, idx=index) for index, line in enumerate(lines, start=1)]
		self.modified = datetime(2026, 12, 25, 9, 0, 0, 120000)
		self.saves = 0

	def version(self) -> str:
		return str(self.modified)

	def snapshot(self) -> list[dict]:
		return [dict(line) for line in self.lines]


class FakeDoc:
	def __init__(self, table: FakeTable):
		self._table = table
		self.doctype = DOCTYPE
		self.name = table.name
		self.modified = table.modified
		self.lines = [SimpleNamespace(**line) for line in table.lines]

	def check_permission(self, permission_type):
		if permission_type != "write":
			raise AssertionError(permission_type)

	def get(self, fieldname):
		return getattr(self, fieldname)

	def set(self, fieldname, rows):
		setattr(self, fieldname, list(rows))

	def save(self):
		self._table.lines = [dict(vars(row)) for row in self.lines]
		self._table.modified = self._table.modified + timedelta(seconds=7)
		self._table.saves += 1
		self.modified = self._table.modified


def reorder(table: FakeTable, rows, writable=("title", "lines")) -> dict:
	"""One member sends a new row order for the `lines` table of the version they opened."""
	meta = FakeMeta()

	def throw(message, exception=None):
		raise (exception or Exception)(message)

	def get_doc(doctype, name, for_update=False):
		if (doctype, name, for_update) != (DOCTYPE, table.name, True):
			raise AssertionError((doctype, name, for_update))
		return FakeDoc(table)

	def permitted(doctype, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
		if (doctype, user, permission_type) != (DOCTYPE, MEMBER, "write"):
			raise AssertionError((doctype, user, permission_type))
		return list(writable)

	fake_frappe = SimpleNamespace(
		session=SimpleNamespace(user=MEMBER),
		local=SimpleNamespace(response={}),
		form_dict={
			"doctype": DOCTYPE,
			"name": table.name,
			"version": table.version(),
			"table": "lines",
			"rows": rows,
		},
		get_meta=lambda doctype: meta,
		get_doc=get_doc,
		_=lambda text, context=None: text,
		throw=throw,
		PermissionError=PermissionError,
	)
	with (
		patch.object(collection_api, "require_session", return_value=MEMBER),
		patch.object(record_edit, "frappe", fake_frappe),
		patch.object(row_order, "frappe", fake_frappe),
		patch.object(row_order, "get_permitted_fields", permitted),
		patch.object(version_check, "frappe", fake_frappe),
		patch.object(version_check, "_", fake_frappe._),
	):
		return collection_api.reorder_rows()


class TestCC82(unittest.TestCase):
	def test_cc_82_a_third_row_moves_to_the_top_with_its_fields(self):
		"""CC-82-A: the third row moves to the top. Each row keeps its own fields."""
		table = FakeTable(
			"CC82-A-0001",
			[
				{"name": "cc82a-row-1", "item": "Kalem A1", "qty": 1},
				{"name": "cc82a-row-2", "item": "Kalem A2", "qty": 2},
				{"name": "cc82a-row-3", "item": "Kalem A3", "qty": 3},
			],
		)
		opened = table.version()

		saved = reorder(table, json.dumps(["cc82a-row-3", "cc82a-row-1", "cc82a-row-2"]))

		self.assertEqual(
			table.lines,
			[
				{"name": "cc82a-row-3", "item": "Kalem A3", "qty": 3, "idx": 1},
				{"name": "cc82a-row-1", "item": "Kalem A1", "qty": 1, "idx": 2},
				{"name": "cc82a-row-2", "item": "Kalem A2", "qty": 2, "idx": 3},
			],
		)
		self.assertEqual(saved, {"name": "CC82-A-0001", "version": table.version()})
		self.assertNotEqual(saved["version"], opened)
		self.assertEqual(table.saves, 1)

	def test_cc_82_b_duplicate_row_identity_keeps_the_order(self):
		"""CC-82-B: the new order names one row twice. The order does not change."""
		table = FakeTable(
			"CC82-B-0002",
			[
				{"name": "cc82b-row-1", "item": "Kalem B1", "qty": 10},
				{"name": "cc82b-row-2", "item": "Kalem B2", "qty": 20},
				{"name": "cc82b-row-3", "item": "Kalem B3", "qty": 30},
			],
		)
		before = table.snapshot()
		opened = table.version()

		with self.assertRaises(record_edit.InvalidSaveRequest):
			reorder(table, ["cc82b-row-3", "cc82b-row-3", "cc82b-row-1"])

		self.assertEqual(table.lines, before)
		self.assertEqual(table.version(), opened)
		self.assertEqual(table.saves, 0)

	def test_cc_82_order_must_name_every_current_row_exactly_once(self):
		"""A missing or unknown row identity is refused. Nothing is saved."""
		table = FakeTable(
			"CC82-C-0003",
			[
				{"name": "cc82c-row-1", "item": "Kalem C1", "qty": 1},
				{"name": "cc82c-row-2", "item": "Kalem C2", "qty": 2},
			],
		)
		before = table.snapshot()
		for rows in (["cc82c-row-2"], ["cc82c-row-2", "cc82c-row-9"], [], "not json", [1, 2]):
			with self.subTest(rows=rows), self.assertRaises(record_edit.InvalidSaveRequest):
				reorder(table, rows)
		self.assertEqual(table.lines, before)
		self.assertEqual(table.saves, 0)

	def test_cc_82_table_without_write_right_is_refused(self):
		"""A table field outside the member's write right is refused before the lock."""
		table = FakeTable("CC82-D-0004", [{"name": "cc82d-row-1", "item": "Kalem D1", "qty": 1}])
		before = table.snapshot()

		with self.assertRaises(PermissionError):
			reorder(table, ["cc82d-row-1"], writable=("title",))

		self.assertEqual(table.lines, before)
		self.assertEqual(table.saves, 0)


if __name__ == "__main__":
	unittest.main()
