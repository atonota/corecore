# SPDX-License-Identifier: MIT
"""CC-P434 on a real site: Insights v3.52.2 reads rows and fields through the Corecore rules.

Run it on a bench site with Insights installed, such as the "cc-p434" trial site:

	bench --site cc-p434 run-tests --app platform_core --module platform_core.tests.test_cc_p434_site

Two invented members with the "Insights User" role read the same table through the Insights API.
A Corecore record rule ("PLT Access Rule", own scope) decides the rows, and a permission level that
no member holds hides one field. No stand-in filter takes part. A site without Insights skips them.
"""

from __future__ import annotations

import unittest

import frappe
from frappe.tests import IntegrationTestCase

DOCTYPE = "CC P434 Order"
TABLE = "tabCC P434 Order"
# A native query an Insights author would write. It reads the hidden field of every row.
NATIVE_SQL = "select margin from `tabCC P434 Order`"
SITE_DB = "Site DB"
NORTH = "selin@cc-p434-north.example.test"
SOUTH = "kerem@cc-p434-south.example.test"
# Invented orders of one company site and the member who owns each.
ORDERS = (("SO-0001", NORTH, 120, 30), ("SO-0002", SOUTH, 340, 85), ("SO-0003", NORTH, 75, 12))


class InsightsSiteTest(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		if "insights" not in frappe.get_installed_apps():
			raise unittest.SkipTest("Insights is not installed; run this module on the cc-p434 trial site.")
		from insights.tests.factories import create_user

		frappe.set_user("Administrator")
		for user in (NORTH, SOUTH):
			create_user(user, roles="Insights User", user_type="Website User")
		if not frappe.db.exists("DocType", DOCTYPE):
			frappe.get_doc(
				{
					"doctype": "DocType",
					"name": DOCTYPE,
					"module": "Access",
					"custom": 1,
					"autoname": "field:order_no",
					"fields": [
						{"fieldname": "order_no", "fieldtype": "Data", "label": "Order", "unique": 1},
						{"fieldname": "amount", "fieldtype": "Int", "label": "Amount"},
						# Permission level 1: the Corecore field level hides it from every member.
						{"fieldname": "margin", "fieldtype": "Int", "label": "Margin", "permlevel": 1},
					],
					"permissions": [
						{"role": "System Manager", "read": 1, "write": 1, "create": 1, "delete": 1},
						{"role": "Insights User", "read": 1},
					],
				}
			).insert()
		for order_no, owner, amount, margin in ORDERS:
			if not frappe.db.exists(DOCTYPE, order_no):
				doc = frappe.get_doc({"doctype": DOCTYPE, "order_no": order_no, "amount": amount, "margin": margin})
				doc.insert()
				frappe.db.set_value(DOCTYPE, order_no, "owner", owner, update_modified=False)
		rule = {"document_type": DOCTYPE, "role": "Insights User"}
		if not frappe.db.exists("PLT Access Rule", rule):
			frappe.get_doc(
				{"doctype": "PLT Access Rule", **rule, "title": "CC-P434 own orders", "is_active": 1, "scope": "own", "match_field": "owner",
				"allow_read": 1}
			).insert()
		table = {"data_source": SITE_DB, "table": TABLE}
		if not frappe.db.exists("Insights Table v3", table):
			frappe.get_doc({"doctype": "Insights Table v3", **table, "label": DOCTYPE}).insert(ignore_permissions=True)

	def tearDown(self) -> None:
		frappe.set_user("Administrator")

	def read_as(self, user: str) -> dict:
		from insights.api.data_sources import get_data_source_table, get_data_source_table_columns

		frappe.set_user(user)
		return {
			"rows": sorted(row["name"] for row in get_data_source_table(SITE_DB, TABLE)["rows"]),
			"columns": {column["column"] for column in get_data_source_table_columns(SITE_DB, TABLE)},
		}

	def test_a_two_members_open_the_same_table_and_see_their_rows(self) -> None:
		self.assertEqual(self.read_as(NORTH)["rows"], ["SO-0001", "SO-0003"])
		self.assertEqual(self.read_as(SOUTH)["rows"], ["SO-0002"])

	def test_b_hidden_field_is_not_in_the_field_list(self) -> None:
		for user in (NORTH, SOUTH):
			with self.subTest(user=user):
				columns = self.read_as(user)["columns"]
				self.assertIn("amount", columns)
				self.assertNotIn("margin", columns)

	def test_c_native_sql_query_is_refused(self) -> None:
		from insights.tests.factories import create_test_query, create_test_workbook

		from platform_core.access.insights_access import SqlRefusedError

		workbook = create_test_workbook(NORTH, title="CC-P434 SQL")
		with self.assertRaises(SqlRefusedError):
			create_test_query(
				NORTH,
				workbook.name,
				title="CC-P434 SQL",
				operations=[{"type": "sql", "data_source": SITE_DB, "raw_sql": NATIVE_SQL}],
			)
