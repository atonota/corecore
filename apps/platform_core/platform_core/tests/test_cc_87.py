# SPDX-License-Identifier: MIT
"""Exercise the collection save endpoint with an isolated unique index per test."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_cc_34 import (
	FakeDoc,
	FakeTable,
	Field,
	UniqueValidationError,
	collection_api,
	record_edit,
	version_check,
)


class TestUniqueField(unittest.TestCase):
	def setUp(self):
		self.table = FakeTable("cc-87", {"code": "initial"})
		self.messages = []
		self.response = {}
		self.taken = set()
		self.error = Exception(1062, "Duplicate entry 'private record' for key 'code'")

	def save(self, code):
		doc = FakeDoc(self.table)
		doc.doctype = "CC87 Trial"
		persist = doc.save

		def save():
			if doc.code in self.taken:
				self.messages.append("private record")
				raise UniqueValidationError(doc.doctype, doc.name, self.error)
			persist()

		def throw(message, exception):
			raise exception(message)

		fields = {key: Field(fieldtype="Data", read_only=0, unique=1) for key in ("code", "alias")}
		meta = SimpleNamespace(
			istable=False, get_field=fields.get, get_masked_fields=lambda parenttype=None: []
		)
		user = "member@example.test"
		form = dict(
			doctype=doc.doctype,
			name=doc.name,
			version=self.table.version(),
			values={"alias": "a", "code": code},
		)
		framework = SimpleNamespace(
			form_dict=form,
			get_meta=lambda name: meta,
			get_doc=lambda *args, **kwargs: doc,
			local=SimpleNamespace(response=self.response),
			UniqueValidationError=UniqueValidationError,
			PermissionError=PermissionError,
			ValidationError=ValueError,
			clear_messages=self.messages.clear,
			throw=throw,
			_=lambda text, **kwargs: text,
			has_permission=lambda *args, **kwargs: True,
		)
		with (
			patch.object(doc, "save", save),
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(collection_api, "frappe", framework),
			patch.object(record_edit, "frappe", framework),
			patch.object(record_edit, "get_permitted_fields", return_value=list(fields)),
			patch.object(version_check, "frappe", framework),
			# The unified error service (CC-178) tells client errors by this test's Frappe classes.
			patch.dict(record_edit.error_response_service.__globals__, {"frappe": framework}),
		):
			return collection_api.save_record()

	def test_new_code_is_saved(self):
		saved_record = self.save("new")
		self.assertEqual(saved_record, {"name": "cc-87", "version": self.table.version()})
		self.assertEqual(self.table.values["code"], "new")
		self.assertEqual(self.response, {})

	def test_taken_code_identifies_only_the_editable_field(self):
		self.taken.add("taken")
		with self.assertRaises(ValueError) as raised:
			self.save("taken")
		self.assertEqual(self.response, {"field_error": {"fieldname": "code", "code": "unique"}})
		self.assertNotIn("private record", str(raised.exception))
		self.assertIsNone(raised.exception.__context__)
		self.assertEqual(self.messages, [])
		self.assertEqual(self.table.saves, 0)

	def test_unsubmitted_index_stays_private(self):
		self.taken.add("taken")
		self.error = Exception(1062, "Duplicate entry 'private record' for key 'hidden'")
		with self.assertRaises(ValueError):
			self.save("taken")
		self.assertEqual(self.response, {})
		self.assertEqual(self.messages, [])

	def test_postgres_constraint_identifies_alias(self):
		self.taken.add("taken")
		self.error = Exception("private record")
		self.error.diag = SimpleNamespace(constraint_name="unique_alias")
		with self.assertRaises(ValueError):
			self.save("taken")
		self.assertEqual(self.response["field_error"]["fieldname"], "alias")
