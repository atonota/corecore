"""G-90: the AI tools mask personal fields by their class in the shared dictionary.

The tests need no Frappe site. When Frappe is not installed, a small stand-in module
supplies only what the imported modules read at import time.
"""

import importlib.util
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

if "frappe" not in sys.modules and importlib.util.find_spec("frappe") is None:
	stand_in = types.ModuleType("frappe")
	stand_in.conf = {}
	stand_in.PermissionError = PermissionError
	stand_in._ = lambda text, context=None: text
	sys.modules["frappe"] = stand_in

import frappe

from platform_core.ai import fields
from platform_core.ai.errors import ToolDenied

REDACTED = "[REDACTED]"


class Field(SimpleNamespace):
	def __init__(self, fieldname, fieldtype="Data", options=None, permlevel=0):
		super().__init__(fieldname=fieldname, fieldtype=fieldtype, options=options, permlevel=permlevel)


class Meta:
	"""The parts of a Frappe Meta that the field rules read. Every field is readable."""

	def __init__(self, name, field_list, istable=False):
		self.name = name
		self.istable = istable
		self.fields = field_list

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		return [field.fieldname for field in self.fields if field.fieldtype not in ("Table",)]

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return [field for field in self.fields if field.fieldtype == "Table"]


CHILD = Meta(
	"Test Bank Row",
	[Field("bank_name"), Field("iban")],
	istable=True,
)
PARENT = Meta(
	"Test Customer",
	[
		Field("title"),
		Field("tax_id"),
		Field("email_id", options="Email"),
		Field("mobile_no", options="Phone"),
		Field("amount", fieldtype="Currency"),
		Field("banks", fieldtype="Table", options=CHILD.name),
	],
)


def child_meta(doctype):
	return {CHILD.name: CHILD}[doctype]


class TestToolFieldMasking(unittest.TestCase):
	"""An AI tool returns a personal field only as a masked value (G-90, field class)."""

	def setUp(self):
		# The denial text is translated. Without a site, keep the English text.
		translation = patch.object(fields, "_", lambda text, context=None: text)
		translation.start()
		self.addCleanup(translation.stop)

	def test_document_masks_personal_fields_and_keeps_the_rest(self):
		record = {
			"name": "CUST-1",
			"title": "Ornek",
			"tax_id": "4840847211",
			"email_id": "ayse.yilmaz@example.com",
			"mobile_no": "0532 000 00 02",
			"amount": 10,
			"banks": [{"name": "row-1", "bank_name": "Banka", "iban": "TR330006100519786457841326"}],
		}
		with patch.object(frappe, "get_meta", child_meta, create=True):
			cleaned = fields.clean(record, PARENT)
		self.assertEqual(cleaned["title"], "Ornek")
		self.assertEqual(cleaned["amount"], 10)
		self.assertEqual(cleaned["tax_id"], REDACTED)
		self.assertEqual(cleaned["email_id"], REDACTED)
		self.assertEqual(cleaned["mobile_no"], REDACTED)
		self.assertEqual(cleaned["banks"][0]["bank_name"], "Banka")
		self.assertEqual(cleaned["banks"][0]["iban"], REDACTED)

	def test_empty_personal_field_stays_empty(self):
		with patch.object(frappe, "get_meta", child_meta, create=True):
			cleaned = fields.clean({"name": "CUST-1", "tax_id": None}, PARENT)
		self.assertIsNone(cleaned["tax_id"])

	def test_list_row_masks_personal_fields(self):
		row = {"name": "CUST-1", "title": "Ornek", "tax_id": "4840847211"}
		self.assertEqual(
			fields.mask_row(row, PARENT), {"name": "CUST-1", "title": "Ornek", "tax_id": REDACTED}
		)

	def test_personal_field_cannot_filter_or_sort(self):
		# A filter on a masked field would tell the client the raw value one guess at a time.
		with self.assertRaises(ToolDenied) as failure:
			fields.check_filterable(PARENT, "tax_id")
		self.assertEqual(failure.exception.code, "field_not_permitted")
		fields.check_filterable(PARENT, "title")

	def test_masked_marker_is_not_written_back(self):
		# A client that read the masked value must not store the marker over the real value.
		with self.assertRaises(ToolDenied) as failure:
			fields.check_not_masked(PARENT.get_field("tax_id"), REDACTED)
		self.assertEqual(failure.exception.code, "invalid_arguments")
		fields.check_not_masked(PARENT.get_field("tax_id"), "4840847211")
		fields.check_not_masked(PARENT.get_field("title"), REDACTED)


if __name__ == "__main__":
	unittest.main()
