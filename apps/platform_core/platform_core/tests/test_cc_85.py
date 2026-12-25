# SPDX-License-Identifier: MIT
"""CC-85: a form is saved only with the field definition version that it was built from.

Expected behaviour comes from task CC-85:

- CC-85-A: a member sends a form built from the current schema. The record is checked against
  the new schema and saved.
- CC-85-B: a member sends a form built from an old schema version. Nothing is saved. The member
  is asked to refresh the form, and the reply returns every value the member typed.

The tests call the product entry points `platform_core.api.meta.get_schema` and
`platform_core.api.collection.save_record`. The real `shell.metadata.shared_schema`,
`shell.schema_version`, `shell.record_edit` and `version_check` code runs. Only the Frappe
services (session, database row, DocType definition, permission engine) are test doubles, so no
site is needed. Each example builds its own invented DocType and record; the examples share no
data. When Frappe is not installed, small stand-in modules supply only the imported names.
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
		has_permission=None,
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
		"frappe.permissions": _module("frappe.permissions", has_permission=None, is_system_user=None),
		"platform_core.api": api,
		"platform_core.shell.http": _module(
			"platform_core.shell.http", require_session=None, conditional_response=None
		),
		"platform_core.shell.cache": _module("platform_core.shell.cache", permission_version=None),
		"platform_core.shell.catalog": _module(
			"platform_core.shell.catalog", CATALOG_VERSION=1, FIELD_COMPONENTS={}
		),
		"platform_core.shell.metadata_policy": _module(
			"platform_core.shell.metadata_policy",
			MetadataPolicy=object,
			load_metadata_policy=None,
			verified_mobile_request=None,
			validate_mobile_policy=None,
		),
		"platform_core.shell.request_policy": _module(
			"platform_core.shell.request_policy",
			BootstrapQuery=object,
			MetadataQuery=object,
			validate_query=lambda query: None,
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
	"platform_core.api.collection",
	"platform_core.shell.metadata",
	"platform_core.shell.record_edit",
	"platform_core.version_check",
)


def _load():
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in NAMES]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in NAMES]


meta_api, collection_api, metadata, record_edit, version_check = _load()

MEMBER = "cc85-member@example.test"
OUTSIDER = "cc85-outsider@example.test"


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""The stored DocType definition. Changing it is what an administrator's schema edit does."""

	def __init__(self, name: str, fields: list[Field]):
		self.name = name
		self.istable = 0
		self.fields = fields

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def add_field(self, **values):
		self.fields.append(Field(permlevel=0, read_only=0, **values))


class FakeTable:
	"""One database row. The clock moves forward on every save, as Frappe's `modified` does."""

	def __init__(self, doctype: str, name: str, values: dict):
		self.doctype = doctype
		self.name = name
		self.values = dict(values)
		self.modified = datetime(2026, 12, 25, 9, 0, 0, 250000)
		self.saves = 0

	def version(self) -> str:
		return str(self.modified)


class FakeDoc:
	def __init__(self, table: FakeTable):
		self._table = table
		self.doctype = table.doctype
		self.name = table.name
		self.modified = table.modified
		self.__dict__.update(table.values)

	def check_permission(self, permission_type):
		if permission_type != "write":
			raise AssertionError(permission_type)

	def update(self, values: dict):
		self.__dict__.update(values)

	def save(self):
		for key, field_value in self.__dict__.items():
			if not key.startswith("_") and key not in {"doctype", "name", "modified"}:
				self._table.values[key] = field_value
		self._table.modified = self._table.modified + timedelta(seconds=5)
		self._table.saves += 1
		self.modified = self._table.modified


class Site:
	"""One isolated site: its own DocType definition, its own record and its own members."""

	def __init__(self, meta: FakeMeta, table: FakeTable, readers=(MEMBER,)):
		self.meta = meta
		self.table = table
		self.readers = set(readers)

	def frappe(self, user: str, form: dict | None = None):
		meta, table = self.meta, self.table

		def throw(message, exception=None):
			raise (exception or Exception)(message)

		def get_meta(doctype):
			if doctype != meta.name:
				raise AssertionError(doctype)
			return meta

		def get_doc(doctype, name, for_update=False):
			if (doctype, name, for_update) != (meta.name, table.name, True):
				raise AssertionError((doctype, name, for_update))
			return FakeDoc(table)

		def has_permission(doctype, ptype="read", doc=None, user=None, **_kwargs):
			if doctype == "User":
				return ptype == "read" and doc == user
			return doctype == meta.name and ptype == "read" and user in self.readers

		return SimpleNamespace(
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(response={}, response_headers={}),
			form_dict=form or {},
			get_meta=get_meta,
			get_doc=get_doc,
			has_permission=has_permission,
			_=lambda text, context=None: text,
			throw=throw,
			clear_messages=lambda: None,
			PermissionError=PermissionError,
		)

	def read_schema(self, user: str = MEMBER) -> dict:
		"""The form opens: it reads the shared schema through the product endpoint."""
		fake = self.frappe(user)
		payload = {
			"schema": {
				"name": self.meta.name,
				"fields": [
					{"fieldname": field.fieldname, "fieldtype": field.fieldtype, "label": field.label}
					for field in self.meta.fields
				],
			}
		}
		with (
			patch.object(meta_api, "require_session", return_value=user),
			patch.object(meta_api, "read_doctype", return_value=payload),
			patch.object(meta_api, "frappe", fake),
			patch.object(metadata, "frappe", fake),
		):
			return meta_api.get_schema(self.meta.name)

	def save(self, user: str, form_version: str, record_version: str, values: dict):
		"""The form is sent through the product save endpoint."""
		form = {
			"doctype": self.meta.name,
			"name": self.table.name,
			"version": record_version,
			"schema_version": form_version,
			"values": values,
		}
		fake = self.frappe(user, form)
		self.response = fake.local.response

		def permitted(doctype, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
			if (doctype, permission_type) != (self.meta.name, "write"):
				raise AssertionError((doctype, permission_type))
			return [field.fieldname for field in self.meta.fields]

		with (
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(collection_api, "frappe", fake),
			patch.object(record_edit, "frappe", fake),
			patch.object(record_edit, "get_permitted_fields", permitted),
			patch.object(version_check, "frappe", fake),
			patch.object(version_check, "_", fake._),
		):
			return collection_api.save_record()


def _trial_site(doctype: str, record: str, values: dict, **kwargs) -> Site:
	meta = FakeMeta(
		doctype,
		[
			Field(fieldname="title", fieldtype="Data", label="Title", permlevel=0, read_only=0),
			Field(fieldname="notes", fieldtype="Small Text", label="Notes", permlevel=0, read_only=0),
		],
	)
	return Site(meta, FakeTable(doctype, record, values), **kwargs)


class CC85CurrentSchemaTest(unittest.TestCase):
	"""CC-85-A runs on its own site with its own DocType and record."""

	def test_cc_85_a_form_with_current_schema_is_saved_against_new_schema(self):
		"""CC-85-A: the schema changed before the form opened. The form saves with the new schema."""
		site = _trial_site("CC85 A Trial Form", "CC85-A-0001", {"title": "A draft", "notes": "A notes"})
		before = site.read_schema()["schema_version"]
		site.meta.add_field(fieldname="priority", fieldtype="Select", label="Priority", options="Low\nHigh")

		opened = site.read_schema()
		self.assertNotEqual(opened["schema_version"], before)
		self.assertEqual([field["fieldname"] for field in opened["fields"]], ["title", "notes", "priority"])

		saved = site.save(
			MEMBER, opened["schema_version"], site.table.version(), {"title": "A final", "priority": "High"}
		)

		self.assertEqual(saved, {"name": "CC85-A-0001", "version": site.table.version()})
		self.assertEqual(site.table.values, {"title": "A final", "notes": "A notes", "priority": "High"})
		self.assertEqual(site.table.saves, 1)
		self.assertNotIn("schema_conflict", site.response)

	def test_label_change_keeps_the_schema_version(self):
		"""A new label or translation changes no stored value, so an open form stays valid."""
		site = _trial_site("CC85 C Trial Form", "CC85-C-0001", {"title": "C"})
		opened = site.read_schema()["schema_version"]
		site.meta.get_field("title").label = "Heading"

		self.assertEqual(site.read_schema()["schema_version"], opened)


class CC85OldSchemaTest(unittest.TestCase):
	"""CC-85-B runs on its own site with its own DocType and record."""

	def test_cc_85_b_old_form_version_asks_for_refresh_without_losing_fields(self):
		"""CC-85-B: the schema changes while the form is open. The old form saves nothing."""
		site = _trial_site("CC85 B Trial Form", "CC85-B-0007", {"title": "B draft", "notes": "B notes"})
		opened = site.read_schema()
		record_version = site.table.version()
		site.meta.add_field(fieldname="due_date", fieldtype="Date", label="Due Date", reqd=1)
		typed = {"title": "B typed title", "notes": "B typed notes"}

		with self.assertRaises(record_edit.SchemaVersionConflict) as refused:
			site.save(MEMBER, opened["schema_version"], record_version, dict(typed))

		self.assertEqual(refused.exception.http_status_code, 409)
		self.assertIn("Refresh the form", str(refused.exception))
		self.assertEqual(site.table.values, {"title": "B draft", "notes": "B notes"})
		self.assertEqual(site.table.saves, 0)
		current = site.read_schema()["schema_version"]
		self.assertEqual(
			site.response["schema_conflict"],
			{
				"code": "SchemaVersionConflict",
				"doctype": "CC85 B Trial Form",
				"name": "CC85-B-0007",
				"current_schema_version": current,
				"values": typed,
			},
		)

		# The refreshed form keeps every typed value and saves with the current schema.
		kept = dict(site.response["schema_conflict"]["values"], due_date="2026-12-31")
		saved = site.save(MEMBER, current, record_version, kept)

		self.assertEqual(saved["name"], "CC85-B-0007")
		self.assertEqual(
			site.table.values, {"title": "B typed title", "notes": "B typed notes", "due_date": "2026-12-31"}
		)

	def test_old_form_of_outsider_gets_no_schema_details(self):
		"""A member without read right on the DocType learns nothing about its current schema."""
		site = _trial_site("CC85 D Trial Form", "CC85-D-0001", {"title": "D"}, readers=(MEMBER,))
		opened = site.read_schema()["schema_version"]
		site.meta.add_field(fieldname="secret_code", fieldtype="Data", label="Code")

		with self.assertRaises(PermissionError):
			site.save(OUTSIDER, opened, site.table.version(), {"title": "D by outsider"})

		self.assertNotIn("schema_conflict", site.response)
		self.assertEqual(site.table.saves, 0)


if __name__ == "__main__":
	unittest.main()
