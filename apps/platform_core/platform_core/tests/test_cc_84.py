# SPDX-License-Identifier: MIT
"""CC-84: the server runs a read-only calculation and builds the result from the source values.

The tests call `platform_core.api.meta.calculate`, the product entry point. The real
`get_doctype`, `visible_schema`, `project_meta`, `read_values` and `Calculator` code runs.
The calculation handler is chosen by the calculation type of the declaration.
Only the Frappe services (session, database, permission engine, hooks) are replaced by test
doubles, so no site is needed and nothing is saved.
Each example builds its own invented DocType and declaration; the "two and three" and
"forged total" examples share no data. The invented DocTypes live only in this test.
When Frappe is not installed, small stand-in modules supply only the imported names.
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

	class ValidationError(Exception):
		pass

	frappe = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=ValidationError,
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
			CalculationQuery=object,
			NumberQuery=object,
			RequiredCheckQuery=object,
			validate_query=None,
		),
	}


def _load():
	names = ("platform_core.api.meta", "platform_core.shell.metadata", "platform_core.shell.calculation")
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in names)


meta_api, metadata, calculation = _load()

USER = "cc84-reader@example.test"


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
		return {"name": self.name, "module": "CC84 Sandbox", "fields": [dict(row) for row in self._rows]}

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_masked_fields(self, parenttype=None):
		return []


def sum_sample(name: str) -> tuple[FakeMeta, list[dict]]:
	"""An invented DocType with two number fields and one read-only total field."""
	meta = FakeMeta(
		name,
		[
			{"fieldname": "first_number", "fieldtype": "Int", "label": "First Number"},
			{"fieldname": "second_number", "fieldtype": "Int", "label": "Second Number"},
			{"fieldname": "total", "fieldtype": "Int", "label": "Total", "read_only": 1},
		],
	)
	declarations = [
		{
			"doctype": name,
			"fieldname": "total",
			"type": "sum",
			"sources": ["first_number", "second_number"],
		}
	]
	return meta, declarations


def _throw(message, exc=Exception):
	raise exc(message)


class CalculationCase(unittest.TestCase):
	"""One sandbox per test: its own DocType, declarations, response headers and save log."""

	def call(self, meta: FakeMeta, declarations: list[dict], values: dict) -> dict:
		self.saved = []
		hooks = {"read_only_calculations": declarations, "read_only_calculation_handlers": []}
		fake_frappe = SimpleNamespace(
			session=SimpleNamespace(user=USER),
			local=SimpleNamespace(response_headers={}),
			db=SimpleNamespace(exists=lambda doctype, name, cache=False: name if name == meta.name else None),
			get_meta=lambda name: meta,
			get_roles=lambda user: ["CC84 Reader"],
			get_hooks=lambda hook: list(hooks[hook]),
			get_doc=lambda *args, **kwargs: self.saved.append(args),
			_=lambda text, context=None: text,
			throw=_throw,
			msgprint=lambda *args, **kwargs: None,
			PermissionError=PermissionError,
			ValidationError=metadata.frappe.ValidationError,
		)
		self.headers = fake_frappe.local.response_headers
		with (
			patch.object(meta_api, "frappe", fake_frappe),
			patch.object(metadata, "frappe", fake_frappe),
			patch.object(calculation, "frappe", fake_frappe),
			patch.object(meta_api, "require_session", return_value=USER),
			patch.object(meta_api, "validate_query"),
			patch.object(metadata, "has_permission", return_value=True),
			patch.object(metadata, "is_system_user", return_value=False),
			patch.object(metadata, "verified_mobile_request", return_value=False),
			patch.object(metadata, "load_metadata_policy", return_value=metadata.MetadataPolicy()),
			patch.object(metadata, "permission_version", return_value="1"),
			patch.object(metadata, "label_translator", return_value=lambda text, **_kwargs: text),
		):
			# A form-encoded request carries the values as JSON text.
			return meta_api.calculate(doctype=meta.name, values=json.dumps(values))


class TestCC84(CalculationCase):
	def test_cc_84_a_two_and_three_sum_to_five(self):
		"""CC-84-A: the "sum" handler adds the numbers two and three."""
		meta, declarations = sum_sample("CC84 Two And Three Sample")

		calculated = self.call(meta, declarations, {"first_number": 2, "second_number": "3"})

		self.assertEqual(calculated, {"doctype": "CC84 Two And Three Sample", "values": {"total": 5}})
		self.assertEqual(self.saved, [])
		self.assertEqual(self.headers.get("Cache-Control"), "private, no-store")

	def test_cc_84_b_forged_total_from_the_client_is_not_used(self):
		"""CC-84-B: the client sends a forged total. The server result comes from the sources."""
		meta, declarations = sum_sample("CC84 Forged Total Sample")

		calculated = self.call(meta, declarations, {"first_number": 7, "second_number": 4, "total": 999})

		self.assertEqual(calculated, {"doctype": "CC84 Forged Total Sample", "values": {"total": 11}})
		self.assertNotEqual(calculated["values"]["total"], 999)
		self.assertEqual(self.saved, [])

	def test_cc_84_unknown_calculation_type_is_refused(self):
		"""A declaration whose type has no handler is a configuration error, not a zero."""
		meta, declarations = sum_sample("CC84 Unknown Type Sample")
		declarations[0]["type"] = "median"

		with self.assertRaises(metadata.frappe.ValidationError):
			self.call(meta, declarations, {"first_number": 1, "second_number": 2})

	def test_cc_84_hidden_source_gives_no_result(self):
		"""A source the user cannot read never takes part in a result."""
		meta, declarations = sum_sample("CC84 Hidden Source Sample")
		meta.get_permitted_fieldnames = lambda **_kwargs: ["first_number", "total"]

		calculated = self.call(meta, declarations, {"first_number": 1, "second_number": 2})

		self.assertEqual(calculated, {"doctype": "CC84 Hidden Source Sample", "values": {}})

	def test_cc_84_text_that_is_not_a_number_is_refused(self):
		meta, declarations = sum_sample("CC84 Text Sample")

		with self.assertRaises(calculation.InvalidCalculationRequest):
			self.call(meta, declarations, {"first_number": "iki", "second_number": 3})

	def test_cc_84_handler_is_chosen_by_type(self):
		"""The calculator calls only the handler that matches the declared type."""
		calls = []

		class CountHandler(calculation.CalculationHandler):
			type = "count"

			def calculate(self, sources):
				calls.append(list(sources))
				return len(sources)

		calculator = calculation.Calculator(
			handlers=[calculation.SumHandler(), CountHandler()],
			declarations=[
				{"doctype": "CC84 Count Sample", "fieldname": "total", "type": "count", "sources": ["a", "b"]}
			],
		)
		payload = {
			"schema": {
				"name": "CC84 Count Sample",
				"fields": [
					{"fieldname": "a", "fieldtype": "Int", "read_only": False},
					{"fieldname": "b", "fieldtype": "Int", "read_only": False},
					{"fieldname": "total", "fieldtype": "Int", "read_only": True},
				],
			}
		}

		with patch.object(calculation, "frappe", SimpleNamespace(_=lambda text, context=None: text)):
			calculated = calculator.calculate(
				payload, {"a": 4, "b": 6, "total": 1}, read_only_fields={"total"}
			)

		self.assertEqual(calculated, {"doctype": "CC84 Count Sample", "values": {"total": 2}})
		self.assertEqual(len(calls), 1)


if __name__ == "__main__":
	unittest.main()
