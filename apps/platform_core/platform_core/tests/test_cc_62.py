# SPDX-License-Identifier: MIT
"""CC-62: a module registers the fields it adds to a record type.

A module declares its fields in the `app_module_fields` hook of its own hooks.py.
The core puts the module name in front of each field name, for example "etiket_summary".
The core merges the field into the record type definition as a "Custom Field".
Each test builds its own site, so the "sample text field" and "same name as a built-in field"
examples share nothing. The "etiket" module and the "Note" type live only in this test.
The core gets no business model.
"""

from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import register_module_fields
from platform_core.shell import app_modules

BUILT_IN_FIELDS = (
	{"fieldname": "title", "fieldtype": "Data", "label": "Title"},
	{"fieldname": "status", "fieldtype": "Select", "label": "Status", "options": "Open\nClosed"},
)


class _Meta:
	"""The definition of one record type: its built-in fields and the merged custom fields."""

	def __init__(self, name: str, fields, module: str = "Notes"):
		self.name = name
		self.module = module
		self.istable = 0
		self.issingle = 0
		self.custom = 0
		self.fields = [frappe._dict(field) for field in fields]

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def snapshot(self) -> list[dict]:
		return [dict(field) for field in self.fields]


class _Database:
	def __init__(self, site: "_Site"):
		self.site = site

	def exists(self, doctype, name=None, *args, **kwargs):
		return doctype == "DocType" and name in self.site.types


class _Site:
	"""One isolated test site with the "etiket" module and the built-in "Note" type."""

	def __init__(self, declared_fields: dict, roles=("System Manager",)):
		self.roles = list(roles)
		self.declared_fields = declared_fields
		self.types = {"Note": _Meta("Note", BUILT_IN_FIELDS)}
		self.saved: list[tuple[str, dict]] = []

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_fields" and app_name == "etiket":
			# Frappe turns each value of a dict hook into a list.
			return {doctype: list(fields) for doctype, fields in self.declared_fields.items()}
		return {}

	def get_meta(self, doctype, *args, **kwargs):
		return self.types[doctype]

	def create_custom_field(self, doctype, df, ignore_validate=False, is_system_generated=True):
		"""Stand in for Frappe: the field joins the record type definition once."""
		meta = self.types[doctype]
		self.saved.append((doctype, dict(df)))
		if meta.get_field(df["fieldname"]) is None:
			meta.fields.append(frappe._dict(df, is_custom_field=1, is_system_generated=is_system_generated))

	def request(self, **kwargs):
		"""One HTTP request to the field registration entry of this site."""
		with ExitStack() as stack:
			enter = stack.enter_context
			enter(patch("platform_core.api.app_modules.require_session"))
			enter(patch.object(frappe.local, "conf", frappe._dict()))
			enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
			enter(patch.object(frappe.local, "session", frappe._dict(user="admin@example.com")))
			enter(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
			enter(patch.object(frappe.local, "db", _Database(self)))
			enter(patch("frappe.get_roles", return_value=self.roles))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_installed_apps",
					return_value=["frappe", "platform_core", "etiket"],
				)
			)
			enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
			enter(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks))
			enter(patch("frappe.get_meta", side_effect=self.get_meta))
			enter(patch("platform_core.shell.app_modules.frappe.get_doctype_app", return_value="notes"))
			enter(
				patch(
					"platform_core.shell.app_modules.create_custom_field",
					side_effect=self.create_custom_field,
				)
			)
			enter(patch("platform_core.shell.app_modules.frappe.clear_cache"))
			return unwrap(register_module_fields)(**kwargs)


class TestModuleFields(TestCase):
	def test_cc_62_a_sample_text_field_appears_on_the_record_type(self):
		"""CC-62-A: the "sample text field" of the module appears on the "Note" type."""
		site = _Site(
			{
				"Note": [
					{
						"fieldname": "summary",
						"fieldtype": "Small Text",
						"label": "Summary",
						"description": "A sample text field of the etiket module.",
						"insert_after": "title",
					}
				]
			}
		)

		registered = site.request(module="etiket")

		self.assertEqual(
			registered, {"module": "etiket", "fields": [{"doctype": "Note", "field": "etiket_summary"}]}
		)
		meta = site.types["Note"]
		added = meta.get_field("etiket_summary")
		self.assertIsNotNone(added)
		self.assertEqual(added.fieldtype, "Small Text")
		self.assertEqual(added.label, "Summary")
		self.assertEqual(added.insert_after, "title")
		self.assertTrue(added.is_custom_field)
		# The built-in fields stay as they were.
		self.assertEqual(meta.snapshot()[:2], [dict(entry) for entry in BUILT_IN_FIELDS])

		# A second call adds nothing new.
		site.request(module="etiket")
		self.assertEqual([entry.fieldname for entry in meta.fields], ["title", "status", "etiket_summary"])

	def test_cc_62_b_same_name_as_built_in_field_leaves_the_type_unchanged(self):
		"""CC-62-B: a field named like a built-in field is refused. The built-in type does not change."""
		for declared in (
			# The bare name of a built-in field.
			{"fieldname": "status", "fieldtype": "Data", "label": "Status"},
			# The full name already belongs to a built-in field.
			{"fieldname": "etiket_status", "fieldtype": "Data", "label": "Status"},
		):
			with self.subTest(fieldname=declared["fieldname"]):
				# A valid field in the same declaration is not written either.
				site = _Site(
					{"Note": [{"fieldname": "summary", "fieldtype": "Data", "label": "Summary"}, declared]}
				)
				site.types["Note"].fields.append(
					frappe._dict(fieldname="etiket_status", fieldtype="Check", label="Old status")
				)
				before = site.types["Note"].snapshot()

				with self.assertRaises(frappe.ValidationError):
					site.request(module="etiket")

				self.assertEqual(site.types["Note"].snapshot(), before)
				self.assertEqual(site.types["Note"].get_field("status").fieldtype, "Select")
				self.assertEqual(site.saved, [])

	def test_only_the_system_manager_registers_fields(self):
		site = _Site(
			{"Note": [{"fieldname": "summary", "fieldtype": "Data", "label": "Summary"}]}, roles=["Guest"]
		)

		with self.assertRaises(frappe.PermissionError):
			site.request(module="etiket")
		self.assertEqual(site.saved, [])

	def test_invalid_declarations_are_refused(self):
		for declared in (
			{"Note": [{"fieldname": "Summary", "fieldtype": "Data", "label": "Summary"}]},
			{"Note": [{"fieldname": "summary", "fieldtype": "Password", "label": "Summary"}]},
			{"Note": [{"fieldname": "summary", "fieldtype": "Link", "label": "Summary", "options": "User"}]},
			{"Note": [{"fieldname": "summary", "fieldtype": "Data", "label": "Summary", "permlevel": 1}]},
			{
				"Note": [
					{"fieldname": "summary", "fieldtype": "Data", "label": "Summary", "fetch_from": "x.y"}
				]
			},
			{"Note": [{"fieldname": "summary", "fieldtype": "Data"}]},
			{"Note": ["summary"]},
			{
				"Note": [
					{"fieldname": "summary", "fieldtype": "Data", "label": "Summary"},
					{"fieldname": "etiket_summary", "fieldtype": "Data", "label": "Summary"},
				]
			},
			{"Missing Type": [{"fieldname": "summary", "fieldtype": "Data", "label": "Summary"}]},
		):
			with self.subTest(declared=declared):
				site = _Site(declared)
				before = site.types["Note"].snapshot()
				with self.assertRaises((frappe.ValidationError, frappe.PermissionError)):
					site.request(module="etiket")
				self.assertEqual(site.types["Note"].snapshot(), before)
				self.assertEqual(site.saved, [])

	def test_core_and_unknown_modules_are_refused(self):
		for module in ("frappe", "platform_core", "belge"):
			with self.subTest(module=module):
				site = _Site({"Note": [{"fieldname": "summary", "fieldtype": "Data", "label": "Summary"}]})
				with self.assertRaises(frappe.PermissionError):
					site.request(module=module)
				self.assertEqual(site.saved, [])

	def test_field_name_joins_module_and_name(self):
		self.assertEqual(app_modules.module_field_name("etiket", "summary"), "etiket_summary")
		self.assertEqual(app_modules.module_field_name("etiket", "etiket_summary"), "etiket_summary")
		self.assertIsNone(app_modules.module_field_name("etiket", "Summary"))
		self.assertIsNone(app_modules.module_field_name("etiket", ""))
