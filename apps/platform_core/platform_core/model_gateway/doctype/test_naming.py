# SPDX-License-Identifier: MIT
"""The registry records keep a UUID name in a text column (MariaDB 10.6 has no uuid type)."""

from uuid import UUID

import frappe
from frappe.tests import IntegrationTestCase

NAMED = (
	"PLT AI Account",
	"PLT AI API",
	"PLT AI Model",
	"PLT AI Prompt Template",
	"PLT AI Provider",
	"PLT AI Route",
	"PLT AI Translation Job",
	"PLT AI Usage Log",
)


class TestUUIDNames(IntegrationTestCase):
	def test_a_new_record_gets_a_uuid_name(self):
		doc = frappe.new_doc("PLT AI Provider")
		doc.update({"provider_name": "Naming fixture", "adapter": "openai"}).insert()
		self.assertEqual(str(UUID(doc.name)), doc.name)
		self.assertEqual(UUID(doc.name).version, 7)

	def test_names_are_text_columns(self):
		for doctype in NAMED:
			with self.subTest(doctype=doctype):
				self.assertEqual(frappe.db.get_column_type(doctype, "name"), "varchar(140)")

	def test_no_gateway_table_has_a_uuid_column(self):
		columns = frappe.db.sql(
			"""select table_name, column_name from information_schema.columns
			where table_schema = database() and data_type = 'uuid'"""
		)
		self.assertEqual(columns, ())
