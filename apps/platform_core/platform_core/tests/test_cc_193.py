# SPDX-License-Identifier: MIT
"""CC-193: a table file is checked against the fields of a document type before anything is written.

Expected behaviour comes from task CC-193:

- CC-193-A: a file with three matching rows. The preview holds three valid rows.
- CC-193-B: the second row holds a value of the wrong type. The preview writes no data.

The tests call the endpoint `platform_core.api.table_import.preview_table`, as a client does. The site is
a stand-in: the document type, its fields, the permission answer and the database are local test
objects. Each case has its own user, file and database stand-in, so one case cannot affect the other.
"""

import unittest
from contextlib import ExitStack
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from platform_core.api import table_import as table_import_api
from platform_core.shell import table_import

DOCTYPE = "CC193 Shipment"
# Labels as the Turkish translation catalog of a site would return them.
TURKISH_LABELS = {
	"Shipment Code": "Gönderi Kodu",
	"City": "İl",
	"Quantity": "Adet",
	"Delivery Date": "Teslim Tarihi",
	"Urgent": "Acil",
	"Internal Note": "İç Not",
}


class Field(SimpleNamespace):
	def __init__(self, fieldname, label, fieldtype="Data", reqd=0, permlevel=0, options=None):
		super().__init__(
			fieldname=fieldname,
			label=label,
			fieldtype=fieldtype,
			reqd=reqd,
			permlevel=permlevel,
			options=options,
			read_only=0,
		)

	def get(self, key, default=None):
		return getattr(self, key, default)


class Meta:
	"""The parts of a Frappe Meta the preview reads. The user may write level 0 only."""

	def __init__(self, fields):
		self.fields = fields
		self.writable_asked_for = []

	def writable_fieldnames(self, meta, user):
		"""Stand-in for the shared field source `shell.metadata.user_writable_fieldnames` (CC-P756)."""
		self.writable_asked_for.append(user)
		return {field.fieldname for field in meta.fields if field.permlevel == 0}


def shipment_meta():
	return Meta(
		[
			Field("shipment_code", "Shipment Code", reqd=1),
			Field("city", "City"),
			Field("quantity", "Quantity", fieldtype="Int", reqd=1),
			Field("delivery_date", "Delivery Date", fieldtype="Date"),
			Field("urgent", "Urgent", fieldtype="Check"),
			Field("section", "Details", fieldtype="Section Break"),
			# Level 1 field. The user may not write it, so a column for it is refused.
			Field("internal_note", "Internal Note", permlevel=1),
		]
	)


MISSING = object()


def set_local(test, name, new_state):
	"""Set request state on `frappe.local` and put the old value back after the test.

	`patch.object(..., create=True)` would delete the attribute afterwards, even when Frappe had set it.
	"""
	previous = getattr(frappe.local, name, MISSING)
	setattr(frappe.local, name, new_state)
	if previous is MISSING:
		test.addCleanup(delattr, frappe.local, name)
	else:
		test.addCleanup(setattr, frappe.local, name, previous)


class SiteStandIn:
	"""One isolated site for one test: its own user, database, meta and permission answer."""

	def __init__(self, test, user, may_create=True):
		self.meta = shipment_meta()
		self.db = MagicMock(name="db")
		self.db.exists.side_effect = lambda doctype, name=None, *args, **kwargs: (
			doctype == "DocType" and name == DOCTYPE
		)
		self.has_permission = MagicMock(return_value=may_create)
		self.get_doc = MagicMock(side_effect=AssertionError("The preview must not build a document."))
		self.new_doc = MagicMock(side_effect=AssertionError("The preview must not build a document."))
		stack = ExitStack()
		test.addCleanup(stack.close)
		set_local(test, "session", frappe._dict(user=user))
		set_local(test, "db", self.db)
		set_local(test, "lang", "tr")
		# `frappe.throw` reads the request flags and keeps the message for the response.
		set_local(test, "flags", frappe._dict())
		set_local(test, "message_log", [])
		# Frappe's own message titles read the catalog. The stand-in site has no catalog.
		stack.enter_context(patch("frappe.translate.get_all_translations", return_value={}))
		stack.enter_context(patch.object(frappe, "get_meta", return_value=self.meta))
		stack.enter_context(
			patch.object(table_import, "user_writable_fieldnames", self.meta.writable_fieldnames)
		)
		stack.enter_context(patch.object(frappe, "has_permission", self.has_permission))
		stack.enter_context(patch.object(frappe, "get_doc", self.get_doc))
		stack.enter_context(patch.object(frappe, "new_doc", self.new_doc))
		turkish = MagicMock(side_effect=lambda text, *args, **kwargs: TURKISH_LABELS.get(text, text))
		stack.enter_context(patch.object(table_import, "_", turkish))
		stack.enter_context(
			patch.object(table_import_api, "_", MagicMock(side_effect=lambda text, *a, **k: text))
		)

	def assert_nothing_written(self, test):
		test.assertEqual(self.get_doc.call_count, 0)
		test.assertEqual(self.new_doc.call_count, 0)
		# The only database read is the check that the document type exists.
		calls = [name for name, _args, _kwargs in self.db.mock_calls]
		test.assertEqual(set(calls), {"exists"})


class TestCC193TablePreview(unittest.TestCase):
	def test_cc_193_a_three_matching_rows_give_three_valid_rows(self):
		site = SiteStandIn(self, "cc193.uyumlu@example.test")
		content = (
			"Gönderi Kodu;İL;Adet;Teslim Tarihi;Acil\n"
			"GN-001;İzmir;3;13.11.2026;Evet\n"
			"GN-002;Isparta;1.250;2026-11-14;Hayır\n"  # noqa: RUF001 (Turkish word)
			"GN-003;Iğdır;12;15.11.2026;\n"  # noqa: RUF001 (Turkish word)
		)

		preview = table_import_api.preview_table(DOCTYPE, content)

		self.assertEqual(preview["errors"], [])
		self.assertTrue(preview["valid"])
		self.assertEqual(preview["doctype"], DOCTYPE)
		self.assertEqual(preview["columns"], ["shipment_code", "city", "quantity", "delivery_date", "urgent"])
		self.assertEqual(len(preview["rows"]), 3)
		self.assertEqual([row["row"] for row in preview["rows"]], [1, 2, 3])
		self.assertEqual(
			preview["rows"][0]["values"],
			{
				"shipment_code": "GN-001",
				"city": "İzmir",
				"quantity": 3,
				"delivery_date": "2026-11-13",
				"urgent": 1,
			},
		)
		self.assertEqual(preview["rows"][1]["values"]["quantity"], 1250)
		self.assertEqual(preview["rows"][2]["values"]["urgent"], None)
		self.assertEqual(preview["written"], 0)
		site.has_permission.assert_called_once_with(DOCTYPE, "create", user="cc193.uyumlu@example.test")
		self.assertEqual(site.meta.writable_asked_for, ["cc193.uyumlu@example.test"])
		site.assert_nothing_written(self)

	def test_cc_193_b_wrong_type_in_second_row_writes_no_data(self):
		site = SiteStandIn(self, "cc193.yanlis.tur@example.test")
		content = (
			"Gönderi Kodu,İl,Adet,Teslim Tarihi\n"
			"GN-101,Ankara,4,01.12.2026\n"
			"GN-102,Bursa,dört,31.02.2026\n"
			"GN-103,Van,2,02.12.2026\n"
		)

		preview = table_import_api.preview_table(DOCTYPE, content)

		self.assertFalse(preview["valid"])
		self.assertEqual(preview["written"], 0)
		self.assertEqual(
			preview["errors"],
			[
				{"row": 2, "column": "Adet", "message": "{0} must be a number.".format("Adet")},
				{
					"row": 2,
					"column": "Teslim Tarihi",
					"message": "{0} must be a date such as 13.11.2026.".format("Teslim Tarihi"),
				},
			],
		)
		# The wrong row is left out. The other rows are shown, but nothing is written.
		self.assertEqual([row["row"] for row in preview["rows"]], [1, 3])
		site.assert_nothing_written(self)

	def test_header_errors_use_row_zero(self):
		site = SiteStandIn(self, "cc193.baslik@example.test")
		content = "Gönderi Kodu,İç Not,Renk\nGN-201,gizli,mavi\n"

		preview = table_import_api.preview_table(DOCTYPE, content)

		self.assertFalse(preview["valid"])
		self.assertEqual(
			[(error["row"], error["column"]) for error in preview["errors"]],
			[(0, "İç Not"), (0, "Renk"), (0, "Adet")],
		)
		site.assert_nothing_written(self)

	def test_required_value_and_whole_number(self):
		site = SiteStandIn(self, "cc193.zorunlu@example.test")
		content = 'Gönderi Kodu,Adet,Acil\n,2,Evet\nGN-302,"2,5",belki\n'

		preview = table_import_api.preview_table(DOCTYPE, content)

		self.assertEqual(
			[(error["row"], error["column"]) for error in preview["errors"]],
			[(1, "Gönderi Kodu"), (2, "Adet"), (2, "Acil")],
		)
		self.assertEqual(preview["rows"], [])
		site.assert_nothing_written(self)

	def test_user_without_create_permission_is_refused(self):
		site = SiteStandIn(self, "cc193.izinsiz@example.test", may_create=False)

		with self.assertRaises(frappe.PermissionError):
			table_import_api.preview_table(DOCTYPE, "Gönderi Kodu,Adet\nGN-401,1\n")

		site.assert_nothing_written(self)

	def test_unknown_doctype_is_refused(self):
		site = SiteStandIn(self, "cc193.bilinmeyen@example.test")

		with self.assertRaises(frappe.PermissionError):
			table_import_api.preview_table("CC193 Missing", "Gönderi Kodu\nGN-501\n")

		site.has_permission.assert_not_called()


class TestCC193DecimalValues(unittest.TestCase):
	def test_turkish_decimal_text_becomes_exact_decimal(self):
		fields = [table_import.ImportField("amount", "Tutar", "Currency", required=True)]
		self.enterContext(patch.object(table_import, "_", lambda text, *args, **kwargs: text))

		preview = table_import.TablePreview(fields, "tr-TR").preview("Tutar\n1.234,50\n0,1\n")

		self.assertEqual(
			[row["values"]["amount"] for row in preview["rows"]], [Decimal("1234.50"), Decimal("0.1")]
		)


if __name__ == "__main__":
	unittest.main()
