# SPDX-License-Identifier: MIT
"""CC-34: a save from an old form cannot overwrite a newer change of the same record.

The tests call `platform_core.api.collection.save_record`, the product entry point. The real
`save_record`, `record_edit.read_save_query` and `version_check.update_with_version` code runs.
Only the Frappe services (session, database row, permission engine) are test doubles, so no site
is needed. Each example builds its own invented sample record; the examples share no data.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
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
		# collection imports the plan gate (CC-166), and the gate imports requests.
		"requests": _module("requests", post=None, RequestException=OSError),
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
	names = ("platform_core.api.collection", "platform_core.shell.record_edit", "platform_core.version_check")
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


collection_api, record_edit, version_check = _load()
VersionConflictError = version_check.VersionConflictError

DOCTYPE = "CC34 Trial Record"
FIRST_MEMBER = "cc34-first@example.test"
SECOND_MEMBER = "cc34-second@example.test"


class UniqueValidationError(Exception):
	pass


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""The parts of a Frappe Meta that the save reads. Both members may write every field."""

	def __init__(self):
		self.name = DOCTYPE
		self.istable = 0
		self.fields = [
			Field(fieldname="title", fieldtype="Data", permlevel=0, read_only=0),
			Field(fieldname="notes", fieldtype="Small Text", permlevel=0, read_only=0),
			Field(fieldname="approved_by", fieldtype="Data", permlevel=1, read_only=0),
		]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return []


class FakeTable:
	"""One database row. The clock moves forward on every save, as Frappe's `modified` does."""

	def __init__(self, name: str, values: dict):
		self.name = name
		self.values = dict(values)
		self.modified = datetime(2026, 12, 23, 9, 0, 0, 120000)
		self.saves = 0

	def version(self) -> str:
		return str(self.modified)


class FakeDoc:
	def __init__(self, table: FakeTable):
		self._table = table
		self.doctype = DOCTYPE
		self.name = table.name
		self.modified = table.modified
		self.__dict__.update(table.values)

	def check_permission(self, permission_type):
		if permission_type != "write":
			raise AssertionError(permission_type)

	def update(self, values: dict):
		self.__dict__.update(values)

	def save(self):
		self._table.values.update({key: getattr(self, key) for key in self._table.values})
		self._table.modified = self._table.modified + timedelta(seconds=7)
		self._table.saves += 1
		self.modified = self._table.modified


class Session:
	"""One member's browser session. It opened the form at `version`."""

	def __init__(self, user: str, table: FakeTable):
		self.user = user
		self.table = table
		self.version = table.version()

	def save(self, values: dict) -> dict:
		table = self.table
		meta = FakeMeta()

		def throw(message, exception=None):
			raise (exception or Exception)(message)

		def get_doc(doctype, name, for_update=False):
			if (doctype, name, for_update) != (DOCTYPE, table.name, True):
				raise AssertionError((doctype, name, for_update))
			return FakeDoc(table)

		def permitted(doctype, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
			if (doctype, user, permission_type) != (DOCTYPE, self.user, "write"):
				raise AssertionError((doctype, user, permission_type))
			return ["title", "notes"]

		self.response = {}
		fake_frappe = SimpleNamespace(
			session=SimpleNamespace(user=self.user),
			local=SimpleNamespace(response=self.response),
			form_dict={"doctype": DOCTYPE, "name": table.name, "version": self.version, "values": values},
			get_meta=lambda doctype: meta,
			get_doc=get_doc,
			_=lambda text, context=None: text,
			throw=throw,
			PermissionError=PermissionError,
			UniqueValidationError=UniqueValidationError,
		)
		with (
			patch.object(collection_api, "require_session", return_value=self.user),
			patch.object(record_edit, "frappe", fake_frappe),
			patch.object(record_edit, "get_permitted_fields", permitted),
			patch.object(version_check, "frappe", fake_frappe),
			patch.object(version_check, "_", fake_frappe._),
		):
			return collection_api.save_record()


class TestCC34(unittest.TestCase):
	def test_reject_large_text_and_object_before_save(self):
		table = FakeTable("CC34-D", {"title": "Original"})
		text = "ç" * (record_edit.MAX_VALUES_BYTES // 2)
		for values in ({"title": text}, '{"title":"' + text + '"}'):
			with self.subTest(kind=type(values)), self.assertRaises(record_edit.InvalidSaveRequest):
				Session(FIRST_MEMBER, table).save(values)
		self.assertEqual(table.saves, 0)

	def test_read_only_fields_are_never_writable(self):
		table = FakeTable("CC34-E", {"title": "Original"})
		meta = FakeMeta()
		for flag, kind in ((1, "Data"), (0, "Read Only")):
			field = meta.get_field("title")
			field.read_only, field.fieldtype = flag, kind
			with patch.dict(Session.save.__globals__, {"FakeMeta": lambda: meta}):
				with self.subTest(kind=kind), self.assertRaises(record_edit.InvalidSaveRequest):
					Session(FIRST_MEMBER, table).save({"title": "Changed"})
		self.assertEqual(table.saves, 0)

	def test_cc_34_a_first_member_saves_new_title_and_version_changes(self):
		"""CC-34-A: the first member changes the title of the version they opened."""
		table = FakeTable("CC34-A-0001", {"title": "Trial A draft", "notes": "first notes"})
		first = Session(FIRST_MEMBER, table)
		opened = first.version

		saved = first.save({"title": "Trial A final"})

		self.assertEqual(table.values, {"title": "Trial A final", "notes": "first notes"})
		self.assertEqual(saved, {"name": "CC34-A-0001", "version": table.version()})
		self.assertNotEqual(saved["version"], opened)
		self.assertEqual(table.saves, 1)

	def test_cc_34_b_old_form_of_second_member_keeps_first_change(self):
		"""CC-34-B: the second member saves the form they opened before the first save."""
		table = FakeTable("CC34-B-0007", {"title": "Trial B draft", "notes": "shared notes"})
		first = Session(FIRST_MEMBER, table)
		second = Session(SECOND_MEMBER, table)
		first.save({"title": "Trial B by first"})
		latest = table.version()

		with self.assertRaises(VersionConflictError) as refused:
			second.save({"title": "Trial B by second", "notes": "second notes"})

		self.assertEqual(table.values, {"title": "Trial B by first", "notes": "shared notes"})
		self.assertEqual(table.version(), latest)
		self.assertEqual(table.saves, 1)
		self.assertEqual(refused.exception.http_status_code, 409)
		self.assertIn("Open the latest version", str(refused.exception))
		self.assertEqual(
			second.response["conflict"],
			{
				"code": "VersionConflictError",
				"doctype": DOCTYPE,
				"name": "CC34-B-0007",
				"current_version": latest,
			},
		)

	def test_cc_34_field_without_write_right_is_refused_before_the_lock(self):
		"""A field outside the member's write right is refused. Nothing is locked or saved."""
		table = FakeTable("CC34-C-0003", {"title": "Trial C", "approved_by": ""})
		member = Session(FIRST_MEMBER, table)

		with self.assertRaises(PermissionError):
			member.save({"approved_by": "cc34-first@example.test"})

		self.assertEqual(table.saves, 0)
		self.assertEqual(table.values["approved_by"], "")


if __name__ == "__main__":
	unittest.main()
