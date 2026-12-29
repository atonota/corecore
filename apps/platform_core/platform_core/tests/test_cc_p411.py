# SPDX-License-Identifier: MIT
"""CC-P411: a module opens the Kanban, Gantt and pivot views of its DocType from its hooks.

The tests call `platform_core.api.collection.list_views`, the product entry point. A fake module
"cc_p411_tasks" on a trial site owns the DocType "CC P411 Task" with a status, a start and an end
field. Only the Frappe services (session, hooks, installed apps, meta, permission engine) are test
doubles, so no site is needed. When Frappe is not installed, small stand-in modules supply only the
imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import nullcontext
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

APP = "cc_p411_tasks"
OTHER_APP = "cc_p411_other"
DOCTYPE = "CC P411 Task"
MEMBER = "cc-p411-member@example.test"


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

	class DoesNotExistError(ValidationError):
		pass

	def throw(message, exc=ValidationError):
		raise exc(message)

	frappe = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		throw=throw,
		PermissionError=PermissionError,
		ValidationError=ValidationError,
		DoesNotExistError=DoesNotExistError,
		db=None,
		get_meta=None,
		get_hooks=None,
		get_installed_apps=None,
		has_permission=None,
	)
	api = _module("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"platform_core.api": api,
		"platform_core.company_rate_limit": _module(
			"platform_core.company_rate_limit", company_rate_limit=decorator
		),
		"platform_core.sdk.delivery": _module(
			"platform_core.sdk.delivery",
			DeliveryPackage=None,
			PackageIncompleteError=Exception,
			PackageRefusedError=Exception,
			SiteSource=None,
			package_file_name=None,
		),
		"platform_core.shell.http": _module("platform_core.shell.http", no_store=None, require_session=None),
		"platform_core.shell.collection": _module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
			check_readable=None,
			invalid_list=None,
		),
		"platform_core.shell.app_modules": _module(
			"platform_core.shell.app_modules",
			closed_modules=lambda: set(),
			_endpoints_open=lambda app, action=None: True,
		),
		"platform_core.shell.list_export": _module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
		"platform_core.shell.record_edit": _module("platform_core.shell.record_edit", save_record=None),
		"platform_core.shell.row_order": _module("platform_core.shell.row_order", reorder_rows=None),
		"platform_core.subscription": _module("platform_core.subscription", require_export=None),
	}


def _load():
	names = ("platform_core.api.collection", "platform_core.shell.collection_views")
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		modules = [importlib.import_module(name) for name in names]
		# The lazy imports of the catalog must find the same stand-ins after the patch ends.
		views = modules[1]
		views._STAND_INS = {
			name: sys.modules[name]
			for name in ("platform_core.shell.collection", "platform_core.shell.app_modules")
		}
		return modules


collection_api, collection_views = _load()
frappe = collection_views.frappe


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""The parts of a Frappe Meta that the view catalog reads."""

	def __init__(self):
		self.name = DOCTYPE
		self.module = "CC P411 Tasks"
		self.issingle = 0
		self.is_virtual = 0
		self.istable = 0
		self.fields = [
			Field(fieldname="subject", fieldtype="Data"),
			Field(fieldname="status", fieldtype="Select"),
			Field(fieldname="starts_on", fieldtype="Date"),
			Field(fieldname="ends_on", fieldtype="Date"),
			Field(fieldname="cost", fieldtype="Currency", permlevel=1),
		]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)


class ViewsCase(unittest.TestCase):
	"""Each test installs its own declarations; the examples share no data."""

	def views(self, declarations: dict[str, list], unreadable=(), installed=(APP,), closed=()):
		meta = FakeMeta()

		def get_hooks(hook, app_name=None):
			return list(declarations.get(app_name, [])) if hook == "collection_views" else []

		def readable_check(probed_meta, user, fieldnames, invalid, *args, **kwargs):
			self.assertEqual(user, MEMBER)
			if any(fieldname in unreadable for fieldname in fieldnames):
				raise frappe.PermissionError

		def module_app(doctype, name, field):
			self.assertEqual((doctype, name, field), ("Module Def", meta.module, "app_name"))
			return APP

		stand_ins = getattr(collection_views, "_STAND_INS", None)
		context = patch.dict(sys.modules, stand_ins) if stand_ins else nullcontext()
		with (
			context,
			patch.object(collection_api, "require_session", return_value=MEMBER),
			patch.object(
				frappe,
				"db",
				SimpleNamespace(
					exists=lambda kind, name: (kind, name) == ("DocType", DOCTYPE), get_value=module_app
				),
			),
			patch.object(frappe, "get_meta", return_value=meta),
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(frappe, "get_hooks", side_effect=get_hooks),
			patch.object(frappe, "get_installed_apps", return_value=list(installed)),
			patch("platform_core.shell.app_modules.closed_modules", return_value=set(closed)),
			patch("platform_core.shell.collection.check_readable", side_effect=readable_check),
		):
			return unwrap(collection_api.list_views)(doctype=DOCTYPE)


def _view(view: str, **fields) -> dict:
	return {"doctype": DOCTYPE, "view": view, "fields": fields}


class TestModuleDeclaresViews(ViewsCase):
	def test_cc_p411_a_module_opens_kanban_with_status_field(self):
		"""CC-P411-A: the collection response holds Kanban with its status field."""
		response = self.views({APP: [_view("kanban", status="status")]})
		self.assertEqual(response["doctype"], DOCTYPE)
		self.assertEqual(
			response["views"],
			[{"view": "table", "fields": {}}, {"view": "kanban", "fields": {"status": "status"}}],
		)
		self.assertEqual(response["closed_views"], [])

	def test_cc_p411_b_missing_field_keeps_view_closed_with_reason(self):
		"""CC-P411-B: a field the DocType does not have keeps the view closed and names the reason."""
		response = self.views(
			{APP: [_view("gantt", start="starts_on", end="finish_date"), _view("kanban", status="state")]}
		)
		self.assertEqual(response["views"], [{"view": "table", "fields": {}}])
		self.assertEqual(
			response["closed_views"],
			[
				{"view": "gantt", "reason": "unknown_field", "role": "end"},
				{"view": "kanban", "reason": "unknown_field", "role": "status"},
			],
		)
		self.assertNotIn("finish_date", repr(response))

	def test_cc_p411_c_without_declaration_only_table_returns(self):
		"""CC-P411-C: with no declaration the response holds only the table view."""
		response = self.views({})
		self.assertEqual(response["views"], [{"view": "table", "fields": {}}])
		self.assertEqual(response["closed_views"], [])


class TestViewFieldRules(ViewsCase):
	def test_unreadable_field_never_enters_the_view_definition(self):
		response = self.views({APP: [_view("pivot", rows="status", value="cost")]}, unreadable={"cost"})
		self.assertEqual(response["views"], [{"view": "table", "fields": {}}])
		self.assertEqual(
			response["closed_views"], [{"view": "pivot", "reason": "field_not_readable", "role": "value"}]
		)
		self.assertNotIn("cost", repr(response))

	def test_gantt_and_pivot_open_with_fitting_fields(self):
		response = self.views(
			{APP: [_view("gantt", start="starts_on", end="ends_on"), _view("pivot", rows="status", value="cost")]}
		)
		self.assertEqual(
			response["views"][1:],
			[
				{"view": "gantt", "fields": {"start": "starts_on", "end": "ends_on"}},
				{"view": "pivot", "fields": {"rows": "status", "value": "cost"}},
			],
		)

	def test_wrong_type_unknown_view_and_duplicate_are_refused(self):
		response = self.views(
			{
				APP: [
					_view("kanban", status="subject"),
					_view("calendar", date="starts_on"),
					_view("gantt", start="starts_on", end="ends_on"),
					_view("gantt", start="ends_on", end="ends_on"),
					_view("pivot", rows="status", extra="status"),
				]
			}
		)
		self.assertEqual([view["view"] for view in response["views"]], ["table", "gantt"])
		self.assertEqual(
			response["closed_views"],
			[
				{"view": "kanban", "reason": "invalid_field_type", "role": "status"},
				{"view": "calendar", "reason": "unknown_view"},
				{"view": "gantt", "reason": "duplicate_view"},
				{"view": "pivot", "reason": "invalid_fields"},
			],
		)

	def test_module_cannot_declare_views_for_another_modules_doctype(self):
		response = self.views(
			{OTHER_APP: [_view("kanban", status="status")]}, installed=(APP, OTHER_APP)
		)
		self.assertEqual(response["views"], [{"view": "table", "fields": {}}])
		self.assertEqual(response["closed_views"], [{"view": "kanban", "reason": "foreign_doctype"}])

	def test_closed_module_declares_nothing(self):
		response = self.views({APP: [_view("kanban", status="status")]}, closed={APP})
		self.assertEqual(response, {"doctype": DOCTYPE, "views": [{"view": "table", "fields": {}}], "closed_views": []})

	def test_doctype_read_right_is_required(self):
		with patch.object(frappe, "has_permission", side_effect=frappe.PermissionError):
			with self.assertRaises(frappe.PermissionError):
				self._denied()

	def _denied(self):
		stand_ins = getattr(collection_views, "_STAND_INS", None)
		context = patch.dict(sys.modules, stand_ins) if stand_ins else nullcontext()
		with (
			context,
			patch.object(collection_api, "require_session", return_value=MEMBER),
			patch.object(frappe, "db", SimpleNamespace(exists=lambda kind, name: True)),
			patch.object(frappe, "get_meta", return_value=FakeMeta()),
		):
			return unwrap(collection_api.list_views)(doctype=DOCTYPE)


if __name__ == "__main__":
	unittest.main()
