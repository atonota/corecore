"""Exercise the panel list export (G-70) through the tenant's HTTP and permission hooks.

The export answers a CSV file. It keeps the list filter, Frappe record rules and field rules,
so a person never exports a record or a field they cannot read in the list.
"""

import csv
import io
import json
from urllib.parse import urlencode

import frappe

from platform_core.tests.shell_http_fixture import (
	CHILD_DOCTYPE,
	PRIVILEGED,
	PROTECTED_DOCTYPE,
	READER,
	ShellHTTPFixture,
)

EXPORT_DOCTYPE = "Shell Export Test"
ORGANIZATION_DOCTYPE = "Shell Export Org"
EXPORT_PATH = "/api/method/platform_core.api.collection.export_list"
OWN_ORGANIZATION = "Shell Export Org A"
OTHER_ORGANIZATION = "Shell Export Org B"
HIDDEN_VALUE = "hidden-value-7c1e"
PASSWORD_VALUE = "password-value-9b2f"
PRIVATE_AMOUNT = 4242


class TestListExport(ShellHTTPFixture):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("DocType", ORGANIZATION_DOCTYPE):
			frappe.get_doc(
				doctype="DocType",
				name=ORGANIZATION_DOCTYPE,
				module="Shell",
				custom=1,
				autoname="field:organization_name",
				fields=[
					{
						"fieldname": "organization_name",
						"fieldtype": "Data",
						"label": "Organization name",
						"unique": 1,
						"reqd": 1,
					}
				],
				permissions=[{"role": "Kabuk Test Reader", "read": 1}],
			).insert()
		if not frappe.db.exists("DocType", EXPORT_DOCTYPE):
			frappe.get_doc(
				doctype="DocType",
				name=EXPORT_DOCTYPE,
				module="Shell",
				custom=1,
				title_field="title",
				fields=[
					{"fieldname": "title", "fieldtype": "Data", "label": "Title", "in_list_view": 1},
					{
						"fieldname": "organization",
						"fieldtype": "Link",
						"label": "Organization",
						"options": ORGANIZATION_DOCTYPE,
						"in_list_view": 1,
						"in_standard_filter": 1,
					},
					{"fieldname": "bucket", "fieldtype": "Data", "label": "Bucket"},
					{
						"fieldname": "hidden_note",
						"fieldtype": "Data",
						"label": "Hidden note",
						"hidden": 1,
						"in_list_view": 1,
					},
					{"fieldname": "api_secret", "fieldtype": "Password", "label": "API secret"},
					{
						"fieldname": "private_amount",
						"fieldtype": "Currency",
						"label": "Private amount",
						"permlevel": 1,
					},
				],
				permissions=[
					{"role": "Kabuk Test Reader", "read": 1},
					{"role": "Kabuk Test Privileged", "read": 1},
					{"role": "Kabuk Test Privileged", "read": 1, "permlevel": 1},
				],
			).insert()
		for organization in (OWN_ORGANIZATION, OTHER_ORGANIZATION):
			if not frappe.db.exists(ORGANIZATION_DOCTYPE, organization):
				record = frappe.get_doc(
					doctype=ORGANIZATION_DOCTYPE, organization_name=organization
				).insert()
				cls.addClassCleanup(cls.remove_fixture, record.doctype, record.name)
		# The reader belongs to one organization. Frappe applies this record rule to every list.
		for user in (READER, PRIVILEGED):
			permission = frappe.get_doc(
				doctype="User Permission",
				user=user,
				allow=ORGANIZATION_DOCTYPE,
				for_value=OWN_ORGANIZATION,
				apply_to_all_doctypes=1,
			).insert()
			cls.addClassCleanup(cls.remove_fixture, permission.doctype, permission.name)
		rows = [
			("Own first", OWN_ORGANIZATION, "A"),
			("Own second", OWN_ORGANIZATION, "A"),
			("Own third", OWN_ORGANIZATION, "B"),
			("=HYPERLINK(\"http://example.test\")", OWN_ORGANIZATION, "B"),
			("Other organization row", OTHER_ORGANIZATION, "A"),
		]
		for title, organization, bucket in rows:
			record = frappe.get_doc(
				doctype=EXPORT_DOCTYPE,
				title=title,
				organization=organization,
				bucket=bucket,
				hidden_note=HIDDEN_VALUE,
				api_secret=PASSWORD_VALUE,
				private_amount=PRIVATE_AMOUNT,
			).insert()
			cls.addClassCleanup(cls.remove_fixture, record.doctype, record.name)
		frappe.db.commit()
		frappe.clear_cache()
		frappe.db.commit()

	@staticmethod
	def remove_fixture(doctype, name):
		frappe.delete_doc(doctype, name, force=True)
		frappe.db.commit()

	def export(self, sid, **params):
		query = {"doctype": EXPORT_DOCTYPE, **params}
		return self.request(f"{EXPORT_PATH}?{urlencode(query)}", sid)

	def table(self, body):
		return list(csv.reader(io.StringIO(body.decode("utf-8"))))

	def titles(self, rows):
		return sorted(row[1] for row in rows[1:])

	def test_export_answers_a_csv_file(self):
		status, headers, body = self.export(self.reader_sid, sort="title", direction="asc")
		self.assertEqual(status, 200, body)
		self.assertTrue(headers["Content-Type"].startswith("text/csv"))
		self.assertIn("attachment", headers["Content-Disposition"])
		self.assertEqual(headers.get("X-Export-Truncated"), "0")
		rows = self.table(body)
		self.assertEqual(rows[0], ["ID", "Title", "Organization"])

	def test_other_organization_records_never_enter_the_file(self):
		status, _unused_headers, body = self.export(self.reader_sid)
		self.assertEqual(status, 200, body)
		rows = self.table(body)
		self.assertEqual(len(rows) - 1, 4)
		self.assertNotIn(b"Other organization row", body)
		self.assertNotIn(OTHER_ORGANIZATION.encode(), body)

		# A filter cannot widen the record rule.
		status, _unused_headers, body = self.export(
			self.reader_sid, filters=json.dumps({"organization": OTHER_ORGANIZATION})
		)
		self.assertEqual(status, 200, body)
		self.assertEqual(self.table(body)[1:], [])

	def test_list_filter_is_kept(self):
		status, _unused_headers, body = self.export(
			self.reader_sid,
			fields=json.dumps(["name", "title", "bucket"]),
			filters=json.dumps([["bucket", "=", "A"]]),
		)
		self.assertEqual(status, 200, body)
		self.assertEqual(self.titles(self.table(body)), ["Own first", "Own second"])

	def test_hidden_password_and_restricted_fields_never_enter_the_file(self):
		for sid in (self.reader_sid, self.privileged_sid):
			status, _unused_headers, body = self.export(sid)
			self.assertEqual(status, 200, body)
			for value in (HIDDEN_VALUE, PASSWORD_VALUE, str(PRIVATE_AMOUNT)):
				self.assertNotIn(value.encode(), body)
			for fieldname in ("hidden_note", "api_secret", "private_amount"):
				with self.subTest(fieldname=fieldname):
					status, _unused_headers, body = self.export(
						sid, fields=json.dumps(["title", fieldname])
					)
					self.assertEqual(status, 403, body)
					status, _unused_headers, body = self.export(
						sid, filters=json.dumps([[fieldname, "like", "%"]])
					)
					self.assertEqual(status, 403, body)
					status, _unused_headers, body = self.export(sid, sort=fieldname)
					self.assertEqual(status, 403, body)

	def test_row_limit(self):
		status, headers, body = self.export(self.reader_sid, limit=2, sort="title", direction="asc")
		self.assertEqual(status, 200, body)
		self.assertEqual(len(self.table(body)) - 1, 2)
		self.assertEqual(headers.get("X-Export-Truncated"), "1")
		for limit in (0, 5001, "many"):
			with self.subTest(limit=limit):
				self.assertEqual(self.export(self.reader_sid, limit=limit)[0], 400)

	def test_formula_cells_are_escaped(self):
		status, _unused_headers, body = self.export(self.reader_sid)
		self.assertEqual(status, 200, body)
		titles = [row[1] for row in self.table(body)[1:]]
		self.assertIn("'=HYPERLINK(\"http://example.test\")", titles)
		self.assertNotIn("=HYPERLINK(\"http://example.test\")", titles)

	def test_unreadable_or_unsupported_doctype_is_refused(self):
		self.assertEqual(self.export(self.reader_sid, doctype=PROTECTED_DOCTYPE)[0], 403)
		self.assertEqual(self.export(self.reader_sid, doctype=CHILD_DOCTYPE)[0], 403)
		self.assertEqual(self.export(None)[0], 403)

	def test_invalid_parameters_are_refused(self):
		for overrides in (
			{"user": PRIVILEGED},
			{"fields": "title"},
			{"fields": json.dumps([])},
			{"fields": json.dumps(["title, name"])},
			{"fields": json.dumps(["missing_field"])},
			{"direction": "up"},
			{"filters": "{"},
			{"filters": json.dumps([["Other DocType", "title", "=", "x"]])},
		):
			with self.subTest(overrides=overrides):
				self.assertEqual(self.export(self.reader_sid, **overrides)[0], 400)

	def test_export_rate_limit_is_per_account(self):
		key = frappe.cache.make_key(f"rl:platform_core.api.collection.export_list:{READER}") + b":60"
		frappe.cache.setex(key, 60, 29)
		try:
			self.assertEqual(self.export(self.reader_sid)[0], 200)
			self.assertEqual(self.export(self.reader_sid)[0], 429)
			self.assertEqual(self.export(self.privileged_sid)[0], 200)
		finally:
			frappe.cache.delete(key)
