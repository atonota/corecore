# SPDX-License-Identifier: MIT
"""CC-208: the server returns the base field schema when the model cannot be reached.

Expected behaviour comes from task CC-208:

- Sample record 208 opens its title field to suggestions. Its money fields stay closed.
- The readable fields come back in record order. When the model cannot be reached, the
  same list comes back as the base schema, with suggestions off.
- CC-208-A: a provider that does not answer asks for the title. The title comes back once,
  with suggestions off.
- CC-208-B: no field may be read. An empty schema comes back and the model is not called.

Each case builds its own cc-208 sandbox: its own site config, DocType, record and user. The
tests call the product entry point `platform_core.sdk.genui.generate`, which reads the real
`platform_core.sdk.schema` and `platform_core.ai.fields` policies. When Frappe is not installed,
a small stand-in module supplies only the framework boundary. The fixture provider stands in
for the model network. No request reaches a real provider and nothing is saved.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

SAMPLE = "CC208 Sample"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _translate(text, *args, **kwargs):
	return text


def _load(module_name):
	if REAL_FRAPPE:
		return importlib.import_module(module_name)
	# Only the frappe key is restored afterwards. The product modules stay loaded, so later
	# lazy imports inside the product find the same modules the tests patch.
	stand_in = types.ModuleType("frappe")
	stand_in._ = _translate
	with patch.dict(sys.modules, {"frappe": stand_in}):
		loaded = importlib.import_module(module_name)
		kept = {name: module for name, module in sys.modules.items() if name.startswith("platform_core")}
	sys.modules.update(kept)
	return loaded


fields = _load("platform_core.ai.fields")
genui = _load("platform_core.sdk.genui")


def _field(fieldname, fieldtype, permlevel=0, read_only=0, options=""):
	return Obj(
		fieldname=fieldname,
		fieldtype=fieldtype,
		options=options,
		read_only=read_only,
		hidden=0,
		permlevel=permlevel,
	)


class _Meta:
	"""Sample DocType: the money fields sit on permission level 1, which the user cannot open."""

	def __init__(self, sandbox):
		self.sandbox = sandbox
		self.name = SAMPLE
		self.istable = False
		self.module = "CC208 Arena"
		self.custom = True
		self.fields = [
			_field("title", "Data"),
			_field("grand_total", "Currency", permlevel=1),
			_field("status", "Select", options="Draft\nApproved"),
			_field("tax_amount", "Currency", permlevel=1),
			_field("notes", "Small Text", read_only=1),
		]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		levels = self.sandbox.levels.get(permission_type, set())
		return [field.fieldname for field in self.fields if field.permlevel in levels]

	def get_permlevel_access(self, permission_type="read"):
		return sorted(self.sandbox.levels.get(permission_type, set()))

	def get_table_fields(self):
		return []


class _Sandbox:
	"""One cc-208 site with its own record, user, permissions and site config."""

	def __init__(self, user):
		self.user = user
		self.levels = {"read": {0}, "write": {0}}
		self.meta = _Meta(self)
		self.doc = Obj(
			doctype=SAMPLE, name="CC208-0001", title="Örnek belge 208", modified="2026-12-25 10:00:00"
		)
		self.frappe = Obj(
			session=Obj(user=user),
			conf={"sdk_ai_fields": {SAMPLE: ["title"]}},
			local=Obj(module_app={}),
			scrub=lambda text: text.lower().replace(" ", "_"),
			get_meta=lambda doctype: self.meta,
			get_hooks=lambda hook, *args, **kwargs: [],
			has_permission=self._has_permission,
			DoesNotExistError=LookupError,
			clear_messages=lambda: None,
			cache=Mock(hget=Mock(return_value=None)),
		)

	def _has_permission(self, doctype, ptype="read", doc=None, **kwargs):
		return doc is self.doc and bool(self.levels.get(ptype))

	def close_all_reads(self):
		self.levels = {"read": set(), "write": set()}

	def generate(self, provider):
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe": self.frappe}))
			stack.enter_context(patch.object(fields, "frappe", self.frappe))
			stack.enter_context(patch.object(fields, "_", _translate))
			stack.enter_context(unittest.TestCase().assertNoLogs(level="DEBUG"))
			return genui.generate(self.doc, provider)


BASE_SCHEMA = [
	{"field": "title", "editable": True, "mode": "manual", "type": "field"},
	{"field": "status", "editable": True, "mode": "manual", "type": "field"},
	{"field": "notes", "editable": False, "mode": "manual", "type": "field"},
]


class CC208SilentProviderTest(unittest.TestCase):
	"""CC-208-A runs in its own sandbox."""

	def setUp(self):
		self.sandbox = _Sandbox("cc208a.kullanici@example.test")

	def test_cc_208_a_silent_provider_returns_title_once_without_suggestion(self):
		provider = Mock(side_effect=TimeoutError)

		nodes = self.sandbox.generate(provider)

		provider.assert_called_once_with(("title",))
		self.assertEqual(nodes, BASE_SCHEMA)
		titles = [node for node in nodes if node["field"] == "title"]
		self.assertEqual(titles, [{"field": "title", "editable": True, "mode": "manual", "type": "field"}])

	def test_cc_208_a_unreachable_provider_returns_base_schema(self):
		for error in (ConnectionRefusedError(), ConnectionResetError(), OSError("name lookup failed")):
			with self.subTest(error=type(error).__name__):
				provider = Mock(side_effect=error)
				self.assertEqual(self.sandbox.generate(provider), BASE_SCHEMA)
				provider.assert_called_once_with(("title",))

	def test_cc_208_a_gateway_that_cannot_reach_model_returns_base_schema(self):
		gateway_error = type("GatewayError", (Exception,), {})
		adapters = types.ModuleType("platform_core.model_gateway.adapters")
		adapters.GatewayError = gateway_error
		with patch.dict(sys.modules, {"platform_core.model_gateway.adapters": adapters}):
			for code in ("timeout", "connect_failed", "endpoint_unavailable", "not_sent"):
				with self.subTest(code=code):
					error = gateway_error(code)
					error.code = code
					self.assertEqual(self.sandbox.generate(Mock(side_effect=error)), BASE_SCHEMA)

	def test_cc_208_a_money_fields_never_reach_the_model_or_the_schema(self):
		provider = Mock(side_effect=TimeoutError)
		nodes = self.sandbox.generate(provider)
		self.assertNotIn("grand_total", {node["field"] for node in nodes})
		self.assertNotIn("tax_amount", {node["field"] for node in nodes})
		self.assertEqual([node["field"] for node in nodes], ["title", "status", "notes"])

	def test_other_provider_failures_are_not_hidden(self):
		for error in (PermissionError("denied"), ValueError("bad reply"), RuntimeError("bug")):
			with self.subTest(error=type(error).__name__), self.assertRaises(type(error)):
				self.sandbox.generate(Mock(side_effect=error))

	def test_answering_provider_keeps_suggestion(self):
		nodes = self.sandbox.generate(Mock(return_value=[{"field": "title", "type": "text"}]))
		self.assertEqual(nodes, [{"field": "title", "editable": True, "mode": "suggest", "type": "text"}])


class CC208NoReadPermissionTest(unittest.TestCase):
	"""CC-208-B runs in its own sandbox."""

	def setUp(self):
		self.sandbox = _Sandbox("cc208b.kullanici@example.test")
		self.sandbox.close_all_reads()

	def test_cc_208_b_no_readable_field_returns_empty_schema_without_model_call(self):
		provider = Mock()

		self.assertEqual(self.sandbox.generate(provider), [])

		provider.assert_not_called()


if __name__ == "__main__":
	unittest.main()
