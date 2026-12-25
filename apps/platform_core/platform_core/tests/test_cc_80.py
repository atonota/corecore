# SPDX-License-Identifier: MIT
"""CC-80: a number field keeps the lower and upper limits written in its definition.

The tests call the product entry points: `platform_core.api.meta.check_number` compares a value
without writing it, and `platform_core.api.collection.save_record` refuses a value over the limit.
The real `get_doctype`, `visible_schema`, `number_bounds` and `record_edit` code runs. Only the
Frappe services (session, database, permission engine) are test doubles, so no site is needed.
Each example builds its own invented DocType and record; the two examples share no data.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import sys
import types
import ast
import unittest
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
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break"),
			get_permitted_fields=None,
		),
		"frappe.permissions": _module("frappe.permissions", has_permission=None, is_system_user=None),
		"platform_core.api": api,
		"platform_core.shell.http": _module(
			"platform_core.shell.http", conditional_response=None, no_store=None, require_session=None
		),
		"platform_core.shell.cache": _module("platform_core.shell.cache", permission_version=None),
		"platform_core.shell.request_policy": _module(
			"platform_core.shell.request_policy",
			BootstrapQuery=object,
			MetadataQuery=object,
			NumberQuery=object,
			CalculationQuery=object,
			RequiredCheckQuery=object,
			validate_query=None,
		),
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


NAMES = (
	"platform_core.api.meta",
	"platform_core.shell.metadata",
	"platform_core.api.collection",
	"platform_core.shell.record_edit",
)


def _load():
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in NAMES]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in NAMES]


meta_api, metadata, collection_api, record_edit = _load()


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""The parts of a Frappe Meta that the shell reads. Every field is readable and writable."""

	def __init__(self, name: str, fields: list[dict]):
		self.name = name
		self.istable = 0
		self._rows = fields
		self.fields = [Field(permlevel=0, read_only=0, **row) for row in fields]

	def as_dict(self) -> dict:
		return {"name": self.name, "module": "CC80 Sandbox", "fields": [dict(row) for row in self._rows]}

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_masked_fields(self, parenttype=None):
		return []


def refuse(message, exception=None):
	raise (exception or Exception)(message)


class Sandbox:
	"""One isolated trial: its own DocType, user, stored record and response headers."""

	def __init__(self, test: unittest.TestCase, doctype: str, user: str, bounds: dict):
		self.test = test
		self.user = user
		self.meta = FakeMeta(
			doctype,
			[
				{"fieldname": "title", "fieldtype": "Data", "label": "Title"},
				{"fieldname": "score", "fieldtype": "Int", "label": "Score", **bounds},
			],
		)
		self.stored = {"title": "Sample", "score": 5}
		self.writable = ["title", "score"]
		self.writes = []
		self.headers = {}

	def frappe(self, form_dict: dict | None = None) -> SimpleNamespace:
		meta = self.meta

		def throw(message, exception=None):
			raise (exception or Exception)(message)

		return SimpleNamespace(
			session=SimpleNamespace(user=self.user),
			local=SimpleNamespace(response_headers=self.headers, response={}),
			form_dict=form_dict or {},
			db=SimpleNamespace(exists=lambda doctype, name, cache=False: name if name == meta.name else None),
			get_meta=lambda name: meta,
			get_roles=lambda user: ["CC80 Member"],
			_=lambda text, context=None: text,
			throw=throw,
			msgprint=lambda *args, **kwargs: None,
			clear_messages=lambda: None,
			PermissionError=PermissionError,
			ValidationError=record_edit.frappe.ValidationError,
		)

	def check(self, number_text: str) -> dict:
		return self.check_field("score", number_text)

	def check_field(self, fieldname: str, number_text: str) -> dict:
		fake = self.frappe()
		with (
			patch.object(meta_api, "frappe", fake),
			patch.object(metadata, "frappe", fake),
			patch.object(meta_api.number_bounds, "frappe", fake),
			patch.object(meta_api, "require_session", return_value=self.user),
			patch.object(meta_api, "validate_query"),
			patch.object(metadata, "has_permission", return_value=True),
			patch.object(metadata, "is_system_user", return_value=False),
			patch.object(metadata, "verified_mobile_request", return_value=False),
			patch.object(metadata, "load_metadata_policy", return_value=metadata.MetadataPolicy()),
			patch.object(metadata, "permission_version", return_value="1"),
			patch.object(metadata, "label_translator", return_value=lambda text, **_kwargs: text),
		):
			return meta_api.check_number(doctype=self.meta.name, fieldname=fieldname, number=number_text)

	def save(self, values: dict) -> dict:
		form = {"doctype": self.meta.name, "name": "CC80-0001", "version": "v1", "values": values}
		fake = self.frappe(form)
		fake.has_permission = lambda kind, action, doc, user: True

		def update(doctype, name, version, changes, message=None):
			self.writes.append(dict(changes))
			self.stored.update(changes)
			return {"name": name, "version": "v2"}

		def permitted(doctype, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
			return list(self.writable)

		with (
			patch.object(collection_api, "frappe", fake),
			patch.object(collection_api, "require_session", return_value=self.user),
			patch.object(record_edit, "frappe", fake),
			patch.object(record_edit.number_bounds, "frappe", fake),
			patch.object(record_edit, "get_permitted_fields", permitted),
			patch.object(record_edit, "update_with_version", update),
		):
			return collection_api.save_record()


class TestCC80(unittest.TestCase):
	def test_cc_80_a_upper_limit_ten_is_accepted(self):
		"""CC-80-A: ten, with limits zero and ten. The upper limit itself is accepted."""
		box = Sandbox(self, "CC80 Range Ten Sample", "cc80-a@example.test", {"min_value": 0, "max_value": 10})

		comparison = box.check("10")

		self.assertEqual(
			comparison,
			{
				"doctype": "CC80 Range Ten Sample",
				"fieldname": "score",
				"value": 10,
				"minimum": 0,
				"maximum": 10,
				"accepted": True,
			},
		)
		self.assertEqual(box.writes, [], "the comparison must not write the number")
		self.assertEqual(box.stored["score"], 5)
		self.assertEqual(box.headers.get("Cache-Control"), "private, no-store")
		self.assertEqual(box.save({"score": 10}), {"name": "CC80-0001", "version": "v2"})
		self.assertEqual(box.stored["score"], 10)

	def test_cc_80_b_eleven_is_not_saved(self):
		"""CC-80-B: the number eleven. A value over the limit is refused and never stored."""
		box = Sandbox(self, "CC80 Eleven Sample", "cc80-b@example.test", {"min_value": "0", "max_value": "10"})

		comparison = box.check("11")

		self.assertFalse(comparison["accepted"])
		self.assertEqual((comparison["value"], comparison["minimum"], comparison["maximum"]), (11, 0, 10))
		with self.assertRaises(record_edit.number_bounds.NumberOutOfRange):
			box.save({"score": 11})
		self.assertEqual(box.writes, [])
		self.assertEqual(box.stored, {"title": "Sample", "score": 5})

	def test_lower_limit_and_bad_values(self):
		box = Sandbox(self, "CC80 Lower Sample", "cc80-c@example.test", {"min_value": 0, "max_value": 10})
		self.assertTrue(box.check("0")["accepted"])
		self.assertFalse(box.check("-1")["accepted"])
		for raw in ("", "abc", "nan", "inf", "1e999999"):
			with self.subTest(raw=raw), self.assertRaises(record_edit.frappe.ValidationError):
				box.check(raw)
		with self.assertRaises(record_edit.number_bounds.NumberOutOfRange):
			box.save({"score": -1})
		for wrong in (True, "ten"):
			with self.subTest(wrong=wrong), self.assertRaises(record_edit.frappe.ValidationError):
				box.save({"score": wrong})
		self.assertEqual(box.writes, [])

	def test_field_without_limits_and_non_number_field(self):
		box = Sandbox(self, "CC80 Open Sample", "cc80-d@example.test", {})
		comparison = box.check("99999")
		self.assertEqual((comparison["minimum"], comparison["maximum"], comparison["accepted"]), (None, None, True))
		self.assertEqual(box.save({"score": 99999}), {"name": "CC80-0001", "version": "v2"})
		# A Data field has no number limits, so the comparison refuses it.
		with self.assertRaises(record_edit.frappe.ValidationError):
			Sandbox(self, "CC80 Open Sample", "cc80-d@example.test", {}).check_field("title", "1")
		self.assertEqual(box.writes, [{"score": 99999}])

	def test_limits_of_a_field_the_member_cannot_change_stay_hidden(self):
		box = Sandbox(self, "CC80 Locked Sample", "cc80-e@example.test", {"min_value": 0, "max_value": 10})
		box.writable = ["title"]
		with self.assertRaises(PermissionError) as refused:
			box.save({"score": 11})
		self.assertNotIn("10", str(refused.exception))
		self.assertEqual(box.writes, [])

	def test_broken_limit_in_the_definition_names_the_definition(self):
		box = Sandbox(self, "CC80 Broken Sample", "cc80-f@example.test", {"max_value": "ten"})
		with self.assertRaises(record_edit.frappe.ValidationError) as refused:
			box.save({"score": 3})
		self.assertIn("field definition", str(refused.exception))
		self.assertEqual(box.writes, [])

	def test_validate_hook_refuses_eleven_on_every_save_path(self):
		"""Desk, REST and server saves run doc_events["*"]["validate"], including child rows."""
		hooks = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
		events = next(
			node.value
			for node in hooks.body
			if isinstance(node, ast.Assign) and node.targets[0].id == "doc_events"
		)
		self.assertIn("platform_core.shell.number_bounds.check_document", ast.literal_eval(events)["*"]["validate"])

		parent = Sandbox(self, "CC80 Hook Sample", "cc80-g@example.test", {"min_value": 0, "max_value": 10})
		child = FakeMeta("CC80 Hook Row", [{"fieldname": "qty", "fieldtype": "Float", "max_value": 10}])
		metas = {parent.meta.name: parent.meta, child.name: child}
		fake = SimpleNamespace(
			flags=SimpleNamespace(),
			get_meta=metas.__getitem__,
			_=lambda text, context=None: text,
			throw=refuse,
			ValidationError=record_edit.frappe.ValidationError,
		)

		def document(score, qty):
			row = Field(doctype=child.name, qty=qty)
			doc = Field(doctype=parent.meta.name, title="Sample", score=score)
			doc.get_all_children = lambda: [row]
			return doc

		check = record_edit.number_bounds.check_document
		with patch.object(record_edit.number_bounds, "frappe", fake):
			check(document(10, 10))
			for score, qty in ((11, 1), (1, 10.5)):
				with self.subTest(score=score, qty=qty), self.assertRaises(
					record_edit.number_bounds.NumberOutOfRange
				):
					check(document(score, qty))
			fake.flags.in_migrate = True
			check(document(11, 11))


if __name__ == "__main__":
	unittest.main()
