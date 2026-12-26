# SPDX-License-Identifier: MIT
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

from platform_core.ai import policy
from platform_core.sdk import (
	Extension,
	GraphemeSegmenter,
	Registry,
	grapheme_length,
	grapheme_truncate,
	preview,
	schema,
)


class ModuleTest(unittest.TestCase):
	def test_isolation(self):
		module = Extension("demo", "notes", ("list",), "1.0.0")
		a = Registry({"demo"}, {"demo"})
		a.register(module)
		self.assertEqual(a.resolve("demo.notes", "list", lambda *args: True), module)
		for b in (Registry(set(), {"demo"}), Registry({"demo"}, set())):
			with self.assertRaises(PermissionError):
				b.register(module)
			with self.assertRaises(PermissionError):
				b.resolve("demo.notes", "list", lambda *args: True)

	def test_permissions_rechecked(self):
		reg = Registry({"sample"}, {"sample"})
		extension = Extension("sample", "test", ("open",), "1.0.0")
		reg.register(extension)
		with self.assertRaises(ValueError):
			reg.register(extension)
		with self.assertRaises(ValueError):
			reg.register(Extension("sample", "../demo", ("open",), "1.0.0"))
		with self.assertRaises(PermissionError):
			reg.resolve("sample.test", "open", lambda *args: False)
		with self.assertRaises(PermissionError):
			reg.resolve("sample.test", "edit", lambda *args: True)


	def test_manifest_catalog(self):
		extension = {"name":"etiket", "actions":["list"], "version":"1.0.0"}
		frappe = Obj(conf={"sdk_enabled_apps":["demo"]}, get_installed_apps=lambda: ["demo"],
			get_hooks=Mock(return_value=[extension]))
		with patch.dict("sys.modules", {"frappe":frappe}):
			self.assertEqual(Registry.current().catalog(), (Extension("demo","etiket",("list",),"1.0.0"),))
			frappe.get_hooks.assert_called_once_with("sdk_modules", app_name="demo")
			del extension["version"]
			with self.assertRaises(ValueError):
				Registry.current()

	def test_reject_invalid_versions(self):
		for version in ["", "latest", "1", "1.0", "01.0.0", None]:
			reg = Registry({"demo"}, {"demo"})
			with self.assertRaises(ValueError):
				reg.register(Extension("demo", "etiket", ("list",), version))
			self.assertEqual(reg.catalog(), ())


def _fieldtype(name):
	"""Frappe field type of a test field. "Password" is a field type name, not a secret."""
	if name == "number":
		return "Int"
	return "Password" if name == "password" else "Data"


class SchemaTest(unittest.TestCase):
	def setUp(self):
		names = ["title", "email", "password", "api_key", "hidden", "blocked", "number", "fixed"]
		fields = [Obj(fieldname=n, fieldtype=_fieldtype(n),
			hidden=n == "hidden", read_only=n == "fixed") for n in names]
		self.doc = Obj(doctype="Example", modified="v2", save=Mock())
		self.frappe = Obj(session=Obj(user="member"), get_hooks=lambda *args: [], has_permission=Mock(return_value=True),
			conf={"sdk_ai_fields": {"Example": names}})
		api = Obj(get_meta=lambda doctype: Obj(fields=fields, istable=False, custom=True),
			readable=lambda doctype: set(names) - {"blocked"}, writable=lambda doctype: set(names),
			is_personal=lambda f: f.fieldname == "email")
		self.enterContext(patch.dict("sys.modules", {"frappe":self.frappe}))
		self.enterContext(patch("platform_core.ai.fields", api, create=True))

	def test_minimum_disclosure(self):
		nodes = schema(self.doc)
		self.assertEqual([node["field"] for node in nodes], ["title", "number", "fixed"])
		self.assertEqual([node["mode"] for node in nodes], ["suggest", "manual", "manual"])
		self.assertFalse(nodes[-1]["editable"])

	def test_no_model_by_default(self):
		self.frappe.conf.clear()
		self.assertTrue(all(n["mode"] == "manual" for n in schema(self.doc)))

	def test_guest_and_denied(self):
		self.frappe.has_permission.return_value = False
		self.assertEqual(schema(self.doc), [])
		self.frappe.has_permission.return_value = True
		self.frappe.session.user = "Guest"
		self.assertEqual(schema(self.doc), [])

	def test_no_credential_documents(self):
		self.doc.doctype = next(iter(policy.CREDENTIAL_DOCTYPES))
		self.assertEqual(schema(self.doc), [])

	def test_proposal_is_not_a_write(self):
		reply = {"field":"title", "text":"İstanbul"}
		self.assertEqual(preview(self.doc, reply, "v2")["text"], "İstanbul")
		with self.assertRaises(ValueError):
			preview(self.doc, reply, "v1")
		with self.assertRaises(ValueError):
			preview(self.doc, {**reply, "confirm":True}, "v2")
		with self.assertRaises(PermissionError):
			preview(self.doc, {**reply, "field":"hidden"}, "v2")
		self.frappe.has_permission.side_effect = lambda doctype, ptype, doc: ptype == "read"
		with self.assertRaises(PermissionError):
			preview(self.doc, reply, "v2")
		self.doc.save.assert_not_called()


class GraphemeTest(unittest.TestCase):
	def test_length_and_truncate_follow_uax29(self):
		segmenter = GraphemeSegmenter()
		self.assertEqual(grapheme_length("👩‍👩‍👧"), 1)
		self.assertEqual(grapheme_length("e\u0301"), 1)
		self.assertEqual(grapheme_truncate("ab👩‍👩‍👧", 2), "ab")
		self.assertEqual(list(segmenter.clusters("ab👩‍👩‍👧")), ["a", "b", "👩‍👩‍👧"])
