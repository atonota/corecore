# SPDX-License-Identifier: MIT
"""CC-79: the server checks a required field without saving the record.

The tests call `platform_core.api.meta.validate_required`, the product entry point. The real
`get_doctype`, `visible_schema`, `project_meta`, `read_values` and `check_required` code runs.
The required flag comes from the DocType definition. Only the Frappe services (session, database,
permission engine) are replaced by test doubles, so no site is needed and nothing is saved.
Each example builds its own invented DocType; the "filled text" and "only spaces" examples share
no data. When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import json
import sys
import types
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

	frappe = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=ValueError,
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
		"platform_core.version_check": _module("platform_core.version_check", update_with_version=None),
		"platform_core.shell.http": _module(
			"platform_core.shell.http", conditional_response=None, require_session=None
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
	}


def _load():
	if REAL_FRAPPE:
		return importlib.import_module("platform_core.api.meta"), importlib.import_module(
			"platform_core.shell.metadata"
		)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return importlib.import_module("platform_core.api.meta"), importlib.import_module(
			"platform_core.shell.metadata"
		)


meta_api, metadata = _load()

USER = "cc79-writer@example.test"


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""The parts of a Frappe Meta that the shell metadata reads. Every field is readable."""

	def __init__(self, name: str, fields: list[dict]):
		self.name = name
		self.istable = 0
		self._rows = fields
		self.fields = [Field(permlevel=0, **row) for row in fields]

	def as_dict(self) -> dict:
		return {"name": self.name, "module": "CC79 Sandbox", "fields": [dict(row) for row in self._rows]}

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_masked_fields(self, parenttype=None):
		return []


class RequiredCheckCase(unittest.TestCase):
	"""One sandbox per test: its own DocType, permissions, response headers and save log."""

	def call(self, meta: FakeMeta, values: dict) -> dict:
		self.saved = []
		fake_frappe = SimpleNamespace(
			session=SimpleNamespace(user=USER),
			local=SimpleNamespace(response_headers={}),
			db=SimpleNamespace(exists=lambda doctype, name, cache=False: name if name == meta.name else None),
			get_meta=lambda name: meta,
			get_roles=lambda user: ["CC79 Writer"],
			get_doc=lambda *args, **kwargs: self.saved.append(args),
			_=lambda text, context=None: text,
			throw=self.fail,
			msgprint=lambda *args, **kwargs: None,
			PermissionError=PermissionError,
		)
		self.headers = fake_frappe.local.response_headers
		with (
			patch.object(meta_api, "frappe", fake_frappe),
			patch.object(metadata, "frappe", fake_frappe),
			patch.object(meta_api, "require_session", return_value=USER),
			patch.object(meta_api, "validate_query"),
			patch.object(metadata, "has_permission", return_value=True),
			patch.object(metadata, "is_system_user", return_value=False),
			patch.object(metadata, "verified_mobile_request", return_value=False),
			patch.object(metadata, "load_metadata_policy", return_value=metadata.MetadataPolicy()),
			patch.object(metadata, "permission_version", return_value="1"),
			# Label translation has its own test (CC-159). Here labels keep their source text.
			patch.object(metadata, "label_translator", return_value=lambda text, **_kwargs: text),
		):
			# A form-encoded request carries the values as JSON text.
			return meta_api.validate_required(doctype=meta.name, values=json.dumps(values))


class TestCC79(RequiredCheckCase):
	def test_cc_79_a_filled_text_is_valid(self):
		"""CC-79-A: a required text field holds filled text."""
		meta = FakeMeta(
			"CC79 Filled Sample",
			[
				{"fieldname": "title", "fieldtype": "Data", "label": "Title", "reqd": 1},
				{"fieldname": "notes", "fieldtype": "Small Text", "label": "Notes"},
			],
		)

		check = self.call(meta, {"title": "Sample title", "notes": ""})

		self.assertEqual(check, {"doctype": "CC79 Filled Sample", "valid": True, "errors": []})
		self.assertEqual(self.saved, [])
		self.assertEqual(self.headers.get("Cache-Control"), "private, no-store")

	def test_cc_79_b_only_spaces_returns_error_with_field_name(self):
		"""CC-79-B: a required text field holds only spaces, checked on its own DocType."""
		meta = FakeMeta(
			"CC79 Blank Sample",
			[
				{"fieldname": "subject", "fieldtype": "Data", "label": "Subject", "reqd": 1},
				{"fieldname": "remarks", "fieldtype": "Small Text", "label": "Remarks"},
			],
		)

		check = self.call(meta, {"subject": "   \t ", "remarks": "  "})

		self.assertEqual(check["doctype"], "CC79 Blank Sample")
		self.assertFalse(check["valid"])
		self.assertEqual(
			check["errors"],
			[{"fieldname": "subject", "label": "Subject", "message": "Subject is required."}],
		)
		self.assertEqual(self.saved, [])


if __name__ == "__main__":
	unittest.main()
