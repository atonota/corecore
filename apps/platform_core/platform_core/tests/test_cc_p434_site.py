# SPDX-License-Identifier: MIT
"""CC-P434 on a real site: Insights v3.52.2 reads rows and fields through the Corecore rules.

Run it on a bench site with Insights installed, such as the "cc-p434" trial site:

	bench --site cc-p434 run-tests --app platform_core --module platform_core.tests.test_cc_p434_site

Two invented members with the "Insights User" role read the same table through the Insights API.
A Corecore record rule ("PLT Access Rule", own scope) decides the rows, and a permission level that
no member holds hides one field. No stand-in filter takes part. The same two members open one
shared dashboard, its cache and its export, and a guest reaches no Insights entry. A site without
Insights skips them, so a run on a site without Insights proves nothing.
Status without bench, MariaDB and Docker: `not_run` (not proven until run on the cc-p434 trial site).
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

		from insights.api.workbooks import update_share_permissions

		# One shared dashboard: a table chart of the orders, one row per order.
		workbook = frappe.get_doc({"doctype": "Insights Workbook", "title": "CC-P434 shared"}).insert()
		query = frappe.get_doc({"doctype": "Insights Query v3", "title": "CC-P434 orders", "workbook": workbook.name,
			"use_live_connection": 1, "is_builder_query": 1, "operations": [{"type": "source",
			"table": {"type": "table", "data_source": SITE_DB, "table_name": TABLE}}]}).insert()
		config = {"limit": 50, "columns": [], "order_by": [],
			"rows": [{"dimension_name": "name", "column_name": "name", "data_type": "String"}],
			"values": [{"measure_name": "count", "column_name": "name", "aggregation": "count", "data_type": "Integer"}]}
		cls.chart = frappe.get_doc({"doctype": "Insights Chart v3", "title": "CC-P434 orders", "workbook": workbook.name,
			"query": query.name, "chart_type": "Table", "config": config, "visibility": "Everyone"}).insert().name
		cls.dashboard = frappe.get_doc({"doctype": "Insights Dashboard v3", "title": "CC-P434 orders",
			"workbook": workbook.name, "visibility": "Everyone",
			"items": [{"type": "chart", "chart": cls.chart, "layout": {"i": cls.chart, "x": 0, "y": 0, "w": 10, "h": 8}}],
		}).insert().name
		update_share_permissions(workbook.name, [{"user": user, "read": 1, "write": 0} for user in (NORTH, SOUTH)])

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

	def dashboard_rows(self, user: str, force: bool = False) -> list[str]:
		from insights.api.view import get_chart_data
		from insights.insights.doctype.insights_data_source_v3.insights_data_source_v3 import db_connections

		frappe.set_user(user)
		with db_connections():
			return sorted(row["name"] for row in get_chart_data(self.chart, self.dashboard, force=force)["rows"])

	def test_a_two_members_open_the_same_dashboard_and_its_cache(self) -> None:
		self.assertEqual(self.dashboard_rows(NORTH, force=True), ["SO-0001", "SO-0003"])
		# The second reader comes after the first one's answer is cached: the cache keeps their rows apart.
		self.assertEqual(self.dashboard_rows(SOUTH), ["SO-0002"])
		self.assertEqual(self.dashboard_rows(NORTH), ["SO-0001", "SO-0003"])

	def test_a_export_holds_only_the_readers_rows(self) -> None:
		from insights.api.view import download_chart_rows

		frappe.set_user(SOUTH)
		download_chart_rows(self.chart, self.dashboard, format="csv")
		exported = frappe.safe_decode(frappe.response.filecontent)
		self.assertIn("SO-0002", exported)
		self.assertNotIn("SO-0001", exported)
		self.assertNotIn("SO-0003", exported)

	def test_a_guest_reaches_no_insights_entry(self) -> None:
		from werkzeug.test import EnvironBuilder

		from platform_core.access import insights_access

		path = "/api/method/insights.api.view.get_chart_data"
		frappe.set_user("Guest")
		request_was = getattr(frappe.local, "request", None)
		frappe.local.request = EnvironBuilder(path=path, method="GET").get_request()
		frappe.local.form_dict = frappe._dict(chart=self.chart, dashboard=self.dashboard)
		try:
			with self.assertRaises(frappe.PermissionError):
				insights_access.guard_request()
		finally:
			frappe.local.request = request_was
			frappe.local.form_dict = frappe._dict()

	def test_b_hidden_field_is_not_in_the_returned_rows(self) -> None:
		from insights.api.data_sources import get_data_source_table

		for user in (NORTH, SOUTH):
			frappe.set_user(user)
			with self.subTest(user=user):
				table = get_data_source_table(SITE_DB, TABLE)
				for row in table["rows"]:
					self.assertNotIn("margin", row)
				self.assertNotIn("margin", str(table.get("columns")))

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
