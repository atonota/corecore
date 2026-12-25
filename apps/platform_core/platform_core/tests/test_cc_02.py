# SPDX-License-Identifier: MIT
"""CC-02: a record links only to an existing record of the type its field schema names.

The item and collection types live only in this test. The product gets no new data model.
The test runs the save hook that hooks.py registers, so it needs no Frappe bench.
"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

from platform_core.sdk import links

HOOK = "platform_core.sdk.links.check_links"
ITEM, COLLECTION = "CC02 Item", "CC02 Collection"


class LinkError(Exception):
	pass


def _field(name, fieldtype, options=""):
	return Obj(fieldname=name, fieldtype=fieldtype, options=options)


class _Doc(Obj):
	def get(self, key):
		return getattr(self, key, None)

	def get_all_children(self):
		return list(getattr(self, "rows", []))


class _Site:
	"""One site with its own database. Saving runs the hooks like Frappe does."""

	def __init__(self):
		self.tables = {"DocType": {ITEM: {}, COLLECTION: {}}, ITEM: {}, COLLECTION: {}}
		self.metas = {
			ITEM: Obj(
				issingle=False, fields=[_field("title", "Data"), _field("collection", "Link", COLLECTION)]
			),
			COLLECTION: Obj(issingle=False, fields=[_field("title", "Data")]),
		}

		def throw(message, exc=Exception, **kwargs):
			raise exc(message)

		self.frappe = Obj(
			flags=Obj(in_install=False, in_migrate=False, in_import=False, in_patch=False, mute_messages=False),
			# CC-02 checks existence. The user here can read every record. CC-81 tests read permission.
			session=Obj(user="cc02.user@example.test"),
			has_permission=lambda doctype, ptype="read", doc=None, user=None: True,
			get_meta=self.metas.__getitem__,
			db=Obj(exists=lambda doctype, name: name if name in self.tables.get(doctype, {}) else None),
			LinkValidationError=LinkError,
			throw=throw,
			_=lambda text: text,
		)

	def save(self, doctype, name, **values):
		doc = _Doc(doctype=doctype, name=name, flags=Obj(ignore_links=False), **values)
		with patch.dict("sys.modules", {"frappe": self.frappe}):
			for hook in _validate_hooks():
				_resolve(hook)(doc, "validate")
		self.tables[doctype][name] = values
		return doc

	def items_of(self, collection):
		return [name for name, row in self.tables[ITEM].items() if row.get("collection") == collection]


def _validate_hooks():
	source = Path(links.__file__).parents[1] / "hooks.py"
	for node in ast.parse(source.read_text()).body:
		if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "doc_events" for t in node.targets):
			return ast.literal_eval(node.value)["*"]["validate"]
	raise AssertionError("doc_events is missing")


def _resolve(path):
	module, name = path.rsplit(".", 1)
	if module != "platform_core.sdk.links":
		# Other "*" hooks need a bench. This test only runs the link check.
		return lambda doc, method: None
	return getattr(links, name)


class CC02LinkTest(unittest.TestCase):
	def setUp(self):
		self.site = _Site()
		self.site.save(COLLECTION, "K1", title="K1")
		self.site.save(COLLECTION, "K2", title="K2")

	def test_cc_02_a_item_shows_only_in_its_collection(self):
		self.assertIn(HOOK, _validate_hooks())
		self.site.save(ITEM, "Ö1", title="Ö1", collection="K1")
		self.assertEqual(self.site.items_of("K1"), ["Ö1"])
		self.assertEqual(self.site.items_of("K2"), [])

	def test_cc_02_b_missing_collection_is_rejected(self):
		with self.assertRaises(LinkError):
			self.site.save(ITEM, "Ö2", title="Ö2", collection="K9")
		self.assertEqual(self.site.tables[ITEM], {})

	def test_target_comes_from_field_schema(self):
		# K1 is a collection, not an item. The schema names the collection type, so the
		# check must not find K1 in another table.
		self.site.tables[ITEM]["Ö0"] = {}
		with self.assertRaises(LinkError):
			self.site.save(ITEM, "Ö3", collection="Ö0")

	def test_dynamic_link_reads_target_from_named_field(self):
		self.site.metas[ITEM].fields += [
			_field("kind", "Link", "DocType"),
			_field("ref", "Dynamic Link", "kind"),
		]
		self.site.tables["DocType"]["DocType"] = {}
		self.site.metas["DocType"] = Obj(issingle=False, fields=[])
		self.site.save(ITEM, "Ö4", kind=COLLECTION, ref="K2")
		with self.assertRaises(LinkError):
			self.site.save(ITEM, "Ö5", kind=COLLECTION, ref="Ö4")
		with self.assertRaises(LinkError):
			self.site.save(ITEM, "Ö6", ref="K2")

	def test_child_rows_are_checked(self):
		row_meta = Obj(issingle=False, fields=[_field("collection", "Link", COLLECTION)])
		self.site.metas["CC02 Row"] = row_meta
		row = _Doc(doctype="CC02 Row", collection="K9")
		with self.assertRaises(LinkError):
			self.site.save(ITEM, "Ö7", rows=[row])

	def test_single_and_virtual_targets(self):
		self.site.tables["DocType"]["CC02 Settings"] = {}
		self.site.metas["CC02 Settings"] = Obj(issingle=True, fields=[])
		self.site.metas[ITEM].fields.append(_field("settings", "Link", "CC02 Settings"))
		self.site.save(ITEM, "Ö9", settings="CC02 Settings")
		with self.assertRaises(LinkError):
			self.site.save(ITEM, "Ö10", settings="K1")
		self.site.metas[COLLECTION].is_virtual = True
		self.site.frappe.DoesNotExistError = KeyError
		self.site.frappe.get_doc = lambda target, name: {"K1": Obj(doctype=target, name="K1")}[name]
		with self.assertRaises(LinkError):
			self.site.save(ITEM, "Ö11", collection="K9")
		self.site.save(ITEM, "Ö11", collection="K1")

	def test_empty_link_and_ignore_flag_are_allowed(self):
		self.site.save(ITEM, "Ö8", title="Ö8")
		doc = _Doc(doctype=ITEM, collection="K9", flags=Obj(ignore_links=True))
		with patch.dict("sys.modules", {"frappe": self.site.frappe}):
			links.check_links(doc)


if __name__ == "__main__":
	unittest.main()
