"""Exercise the collection summary and the list export through the tenant's HTTP and permission hooks.

The list export (G-70) answers a CSV file. It keeps the list filter, Frappe record rules and field
rules, so a person never exports a record or a field they cannot read in the list.
"""

import csv
import io
import json
from unittest.mock import patch
from urllib.parse import urlencode

import frappe

from platform_core.shell import list_export
from platform_core.shell.collection import InvalidSummaryQuery, invalid_query
from platform_core.tests.shell_http_fixture import (
	CHILD_DOCTYPE,
	PRIVILEGED,
	PROTECTED_DOCTYPE,
	READER,
	ShellHTTPFixture,
)

SUMMARY_DOCTYPE = "Shell Summary Test"
SUMMARY_PATH = "/api/method/platform_core.api.collection.group_summary"
EXPORT_DOCTYPE = "Shell Export Test"
ORGANIZATION_DOCTYPE = "Shell Export Org"
EXPORT_PATH = "/api/method/platform_core.api.collection.export_list"
LIST_PATH = "/api/method/platform_core.api.collection.list_records"
VIEWS_PATH = "/api/method/platform_core.api.collection.list_views"
SAVE_PATH = "/api/method/platform_core.api.collection.save_record"
SUBMIT_PATH = "/api/method/platform_core.api.collection.submit_record"
CANCEL_PATH = "/api/method/platform_core.api.collection.cancel_record"
REORDER_PATH = "/api/method/platform_core.api.collection.reorder_rows"
PACKAGE_PATH = "/api/method/platform_core.api.collection.organization_package"
FOREIGN_PACKAGE_ORGANIZATION = "cc29-foreign-org"
OWN_ORGANIZATION = "Shell Export Org A"
OTHER_ORGANIZATION = "Shell Export Org B"
HIDDEN_VALUE = "hidden-value-7c1e"
LOCKED_FIELD_TEXT = "pw-text-9b2f"
PRIVATE_AMOUNT = 4242
MASK_CODE = "mask-code-41d0"
NAMED_DOCTYPE = "Shell Export Named"
NAMED_CODE = "named-code-5e3a"
FORMULA_TITLES = ('=HYPERLINK("http://example.test")', "+SUM(1)", "@cmd", "-2+3")


class TestCollectionSummary(ShellHTTPFixture):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("DocType", SUMMARY_DOCTYPE):
			frappe.get_doc(
				doctype="DocType",
				name=SUMMARY_DOCTYPE,
				module="Shell",
				custom=1,
				fields=[
					{"fieldname": "bucket", "fieldtype": "Data", "label": "Bucket"},
					{"fieldname": "amount", "fieldtype": "Currency", "label": "Amount"},
					{
						"fieldname": "private_amount",
						"fieldtype": "Currency",
						"label": "Private amount",
						"permlevel": 1,
					},
					{
						"fieldname": "assigned_user",
						"fieldtype": "Link",
						"label": "Assigned user",
						"options": "User",
					},
				],
				permissions=[
					{"role": "Kabuk Test Reader", "read": 1, "write": 0},
					{"role": "Kabuk Test Privileged", "read": 1, "write": 1},
					{"role": "Kabuk Test Privileged", "read": 1, "permlevel": 1},
				],
			).insert()
		rule = frappe.get_doc(
			doctype="PLT Access Rule",
			title="Summary reader scope",
			document_type=SUMMARY_DOCTYPE,
			role="Kabuk Test Reader",
			is_active=1,
			scope="own",
			match_field="assigned_user",
			allow_read=1,
		).insert()
		cls.addClassCleanup(cls.remove_fixture, rule.doctype, rule.name)
		fixture_rows = [("A", 8, READER), ("A", 12, READER), ("A", 900, PRIVILEGED)]
		fixture_rows.extend([("B", 3, READER)] * 22)
		for bucket, amount, owner in fixture_rows:
			record = frappe.get_doc(
				doctype=SUMMARY_DOCTYPE,
				bucket=bucket,
				amount=amount,
				private_amount=amount,
				assigned_user=owner,
				owner=owner,
			).insert()
			cls.addClassCleanup(cls.remove_fixture, record.doctype, record.name)
		frappe.db.commit()

	@staticmethod
	def remove_fixture(doctype, name):
		frappe.delete_doc(doctype, name, force=True)
		frappe.db.commit()

	def summary_request(self, sid, **overrides):
		params = {"doctype": SUMMARY_DOCTYPE, "group_by": "bucket", **overrides}
		status, _unused_headers, body = self.request(f"{SUMMARY_PATH}?{urlencode(params)}", sid)
		return status, json.loads(body)

	def test_group_summary_foreign_data_denied(self):
		status, response = self.summary_request(
			self.reader_sid, aggregate="sum", aggregate_field="amount", limit=1
		)
		self.assertEqual(status, 200)
		self.assertEqual(
			response["message"],
			{
				"groups": [{"value": "A", "count": 2, "aggregate": 20}],
				"total_count": 24,
				"truncated": True,
			},
		)

		status, response = self.summary_request(
			self.privileged_sid, aggregate="sum", aggregate_field="amount"
		)
		self.assertEqual(status, 200)
		self.assertEqual(response["message"]["groups"], [{"value": "A", "count": 1, "aggregate": 900}])

	def test_collection_error_uses_turkish_catalog_and_accepts_a_longer_message(self):
		source = "The collection summary parameters are invalid."
		context = "shell.collection"
		with patch.object(frappe.local, "lang", "tr"):
			with self.assertRaises(InvalidSummaryQuery) as caught:
				invalid_query()
		translated = "Koleksiyon özeti için girilen bilgiler geçersiz."
		self.assertEqual(str(caught.exception), translated)

		long_message = translated + " " + "ş" * ((len(translated) * 2 + 4) // 5)
		with patch("frappe._", return_value=long_message) as translate:
			with self.assertRaises(InvalidSummaryQuery) as caught:
				invalid_query()
		translate.assert_called_once_with(source, context=context)
		self.assertEqual(str(caught.exception), long_message)

	def test_collection_keeps_change_tracking_enabled(self):
		for doctype in ("PLT Access Rule", "PLT Identity Link"):
			with self.subTest(doctype=doctype):
				self.assertTrue(frappe.get_meta(doctype).track_changes)

	def test_collection_rate_limit_is_per_account(self):
		key = frappe.cache.make_key(f"rl:platform_core.api.collection.group_summary:{READER}") + b":60"
		frappe.cache.setex(key, 60, 119)
		try:
			self.assertEqual(self.summary_request(self.reader_sid)[0], 200)
			status, response = self.summary_request(self.reader_sid)
			self.assertEqual(status, 429)
			self.assertEqual(response["exc_type"], "RateLimitExceededError")
			self.assertEqual(self.summary_request(self.privileged_sid)[0], 200)
		finally:
			frappe.cache.delete(key)

	def test_average_and_filter_apply_to_visible_rows(self):
		status, response = self.summary_request(
			self.reader_sid,
			aggregate="avg",
			aggregate_field="amount",
			filters=json.dumps([["bucket", "=", "A"]]),
		)
		self.assertEqual(status, 200)
		self.assertEqual(
			response["message"],
			{
				"groups": [{"value": "A", "count": 2, "aggregate": 10}],
				"total_count": 2,
				"truncated": False,
			},
		)

	def test_invalid_parameters_and_unreadable_fields_are_rejected(self):
		for expected, overrides in (
			(400, {"group_by": "missing_field"}),
			(400, {"group_by": "bucket, amount"}),
			(400, {"limit": 101}),
			(400, {"filters": json.dumps([[None, "=", 1]])}),
			(400, {"filters": json.dumps([["User", "name", "=", READER]])}),
			(400, {"aggregate": "sum", "aggregate_field": "bucket"}),
			(400, {"aggregate": "avg"}),
			(403, {"group_by": "private_amount"}),
			(403, {"aggregate": "sum", "aggregate_field": "private_amount"}),
			(403, {"filters": json.dumps({"private_amount": 900})}),
			(403, {"doctype": "PLT Access Rule", "group_by": "name"}),
			(404, {"doctype": "Missing Summary Type"}),
		):
			with self.subTest(overrides=overrides):
				status, _unused_response = self.summary_request(self.reader_sid, **overrides)
				self.assertEqual(status, expected)

	def test_group_summary_guest_denied(self):
		status, _unused_response = self.summary_request(None)
		self.assertEqual(status, 403)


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
					{"fieldname": "masked_code", "fieldtype": "Data", "label": "Masked code", "mask": 1},
					{
						"fieldname": "assigned_user",
						"fieldtype": "Link",
						"label": "Assigned user",
						"options": "User",
					},
					{
						"fieldname": "private_amount",
						"fieldtype": "Currency",
						"label": "Private amount",
						"permlevel": 1,
					},
				],
				permissions=[
					{"role": "Kabuk Test Reader", "read": 1, "write": 0},
					{"role": "Kabuk Test Privileged", "read": 1, "write": 1},
					{"role": "Kabuk Test Privileged", "read": 1, "permlevel": 1},
				],
			).insert()
		if not frappe.db.exists("DocType", NAMED_DOCTYPE):
			# The record id is built from a hidden field, so the id must not be exported either.
			frappe.get_doc(
				doctype="DocType",
				name=NAMED_DOCTYPE,
				module="Shell",
				custom=1,
				autoname="field:hidden_code",
				fields=[
					{"fieldname": "title", "fieldtype": "Data", "label": "Title", "in_list_view": 1},
					{"fieldname": "hidden_code", "fieldtype": "Data", "label": "Hidden code", "hidden": 1},
				],
				permissions=[{"role": "Kabuk Test Reader", "read": 1}],
			).insert()
		if not frappe.db.exists(NAMED_DOCTYPE, NAMED_CODE):
			record = frappe.get_doc(doctype=NAMED_DOCTYPE, title="Named", hidden_code=NAMED_CODE).insert()
			cls.addClassCleanup(cls.remove_fixture, record.doctype, record.name)
		for organization in (OWN_ORGANIZATION, OTHER_ORGANIZATION):
			if not frappe.db.exists(ORGANIZATION_DOCTYPE, organization):
				record = frappe.get_doc(doctype=ORGANIZATION_DOCTYPE, organization_name=organization).insert()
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
			("Own first", OWN_ORGANIZATION, "A", READER),
			("Own second", OWN_ORGANIZATION, "A", READER),
			("Own third", OWN_ORGANIZATION, "B", PRIVILEGED),
			*((title, OWN_ORGANIZATION, "B", PRIVILEGED) for title in FORMULA_TITLES),
			("Other organization row", OTHER_ORGANIZATION, "A", READER),
		]
		for title, organization, bucket, assigned_user in rows:
			record = frappe.get_doc(
				doctype=EXPORT_DOCTYPE,
				title=title,
				organization=organization,
				bucket=bucket,
				hidden_note=HIDDEN_VALUE,
				api_secret=LOCKED_FIELD_TEXT,
				private_amount=PRIVATE_AMOUNT,
				masked_code=MASK_CODE,
				assigned_user=assigned_user,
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
		language = frappe.db.get_value("User", READER, "language") or frappe.db.get_single_value(
			"System Settings", "language"
		)
		expected_id = (
			"Kimlik" if language == "tr" else frappe._("ID", lang=language, context="shell.list_export")
		)
		self.assertEqual(rows[0], [expected_id, "Title", "Organization"])

	def test_export_list_foreign_data_denied(self):
		status, _unused_headers, body = self.export(self.reader_sid)
		self.assertEqual(status, 200, body)
		rows = self.table(body)
		self.assertEqual(len(rows) - 1, 3 + len(FORMULA_TITLES))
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
			for secret in (HIDDEN_VALUE, LOCKED_FIELD_TEXT, MASK_CODE, str(PRIVATE_AMOUNT)):
				self.assertNotIn(secret.encode(), body)
			for fieldname in ("hidden_note", "api_secret", "masked_code", "private_amount"):
				with self.subTest(fieldname=fieldname):
					status, _unused_headers, body = self.export(sid, fields=json.dumps(["title", fieldname]))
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
		for title in FORMULA_TITLES:
			with self.subTest(title=title):
				self.assertIn("'" + title, titles)
				self.assertNotIn(title, titles)

	def test_record_id_built_from_a_hidden_field_is_not_exported(self):
		status, _unused_headers, body = self.export(self.reader_sid, doctype=NAMED_DOCTYPE)
		self.assertEqual(status, 200, body)
		self.assertEqual(self.table(body), [["Title"], ["Named"]])
		self.assertNotIn(NAMED_CODE.encode(), body)
		for params in (
			{"fields": json.dumps(["name", "title"])},
			{"filters": json.dumps([["name", "like", "named%"]])},
			{"sort": "name"},
		):
			with self.subTest(params=params):
				status, _unused_headers, body = self.export(self.reader_sid, doctype=NAMED_DOCTYPE, **params)
				self.assertEqual(status, 403, body)

	def test_access_rule_limits_the_rows(self):
		rule = frappe.get_doc(
			doctype="PLT Access Rule",
			title="Export reader scope",
			document_type=EXPORT_DOCTYPE,
			role="Kabuk Test Reader",
			is_active=1,
			scope="own",
			match_field="assigned_user",
			allow_read=1,
		).insert()
		frappe.db.commit()
		try:
			for filters in (None, json.dumps({"assigned_user": PRIVILEGED})):
				with self.subTest(filters=filters):
					params = {"filters": filters} if filters else {}
					status, _unused_headers, body = self.export(self.reader_sid, **params)
					self.assertEqual(status, 200, body)
					expected = [] if filters else ["Own first", "Own second"]
					self.assertEqual(self.titles(self.table(body)), expected)
		finally:
			self.remove_fixture(rule.doctype, rule.name)

	def test_doctype_with_only_a_record_check_is_refused(self):
		# frappe.get_list does not run has_permission hooks. Such a DocType needs a list condition.
		covered = list_export.list_rules_cover_record_rules
		check = {EXPORT_DOCTYPE: ["app.module.check"]}
		condition = {EXPORT_DOCTYPE: ["app.module.conditions"]}
		self.assertFalse(covered(EXPORT_DOCTYPE, check, {}))
		self.assertFalse(covered(EXPORT_DOCTYPE, {"*": ["app.module.check"]}, {}))
		self.assertTrue(covered(EXPORT_DOCTYPE, check, condition))
		self.assertTrue(covered(EXPORT_DOCTYPE, {}, {}))
		self.assertTrue(
			covered(
				EXPORT_DOCTYPE,
				frappe.get_hooks("has_permission"),
				frappe.get_hooks("permission_query_conditions"),
			)
		)

	def test_unreadable_or_unsupported_doctype_is_refused(self):
		self.assertEqual(self.export(self.reader_sid, doctype=PROTECTED_DOCTYPE)[0], 403)
		self.assertEqual(self.export(self.reader_sid, doctype=CHILD_DOCTYPE)[0], 403)

	def test_export_list_guest_denied(self):
		status, _unused_headers, body = self.export(None)
		self.assertEqual(status, 403, body)
		self.assertNotIn(b"Own first", body)

	def list_records(self, sid, **params):
		query = {
			"doctype": EXPORT_DOCTYPE,
			"fields": json.dumps(["title"]),
			"filters": json.dumps({"title": ["in", ["Own first", "Other organization row"]]}),
			**params,
		}
		status, _unused_headers, body = self.request(f"{LIST_PATH}?{urlencode(query)}", sid)
		return status, json.loads(body)

	def test_list_records_foreign_data_denied(self):
		# The record rule hides the other organization's row; a filter cannot widen it (O-85).
		status, response = self.list_records(self.reader_sid)
		self.assertEqual(status, 200, response)
		self.assertEqual(response["message"], [{"title": "Own first"}])

		status, response = self.list_records(
			self.reader_sid, filters=json.dumps({"organization": OTHER_ORGANIZATION})
		)
		self.assertEqual(status, 200, response)
		self.assertEqual(response["message"], [])

		for fieldname in ("api_secret", "masked_code", "private_amount"):
			with self.subTest(fieldname=fieldname):
				status, _response = self.list_records(
					self.reader_sid, fields=json.dumps(["title", fieldname])
				)
				self.assertEqual(status, 403)

	def test_list_records_guest_denied(self):
		status, response = self.list_records(None)
		self.assertEqual(status, 403, response)
		self.assertNotIn("Own first", json.dumps(response))

	def list_views(self, sid, doctype=EXPORT_DOCTYPE):
		query = urlencode({"doctype": doctype})
		status, _unused_headers, body = self.request(f"{VIEWS_PATH}?{query}", sid)
		return status, json.loads(body)

	def test_list_views_foreign_data_denied(self):
		# CC-P411: a DocType the reader cannot read gives no view definition.
		status, response = self.list_views(self.reader_sid, PROTECTED_DOCTYPE)
		self.assertEqual(status, 403, response)
		self.assertNotIn("closed_views", json.dumps(response))

		# No module declares a view for the test DocType, so only the table view returns.
		status, response = self.list_views(self.reader_sid)
		self.assertEqual(status, 200, response)
		self.assertEqual(
			response["message"],
			{"doctype": EXPORT_DOCTYPE, "views": [{"view": "table", "fields": {}}], "closed_views": []},
		)

	def test_list_views_guest_denied(self):
		status, response = self.list_views(None)
		self.assertEqual(status, 403, response)
		self.assertNotIn("closed_views", json.dumps(response))

	def save_record(self, sid, title, values):
		"""Send the versioned save of CC-34 for the row with this title."""
		name, version = frappe.db.get_value(EXPORT_DOCTYPE, {"title": title}, ["name", "modified"])
		headers = {}
		session = frappe.cache.hget("session", sid) if sid else None
		token = ((session or {}).get("data") or {}).get("csrf_token")
		if token:
			headers["X-Frappe-CSRF-Token"] = token
		status, _unused_headers, body = self.request(
			SAVE_PATH,
			sid,
			method="POST",
			data={
				"doctype": EXPORT_DOCTYPE,
				"name": name,
				"version": str(version),
				"values": json.dumps(values),
			},
			headers=headers,
		)
		return status, body, name

	def test_save_record_guest_denied(self):
		status, body, name = self.save_record(None, "Own first", {"bucket": "Z"})
		self.assertEqual(status, 403, body)
		self.assertNotIn(b"Own first", body)
		self.assertEqual(frappe.db.get_value(EXPORT_DOCTYPE, name, "bucket"), "A")

	def test_save_record_writer_own_organization(self):
		status, body, name = self.save_record(self.privileged_sid, "Own first", {"bucket": "A"})
		self.assertEqual(status, 200, body)
		self.assertEqual(json.loads(body)["message"]["name"], name)

	def test_save_record_foreign_data_denied(self):
		# The reader has no write right. The other organization's row is outside the record rule too.
		for sid, title in (
			(self.reader_sid, "Own first"),
			(self.reader_sid, "Other organization row"),
			(self.privileged_sid, "Other organization row"),
		):
			with self.subTest(title=title, writer=sid == self.privileged_sid):
				status, body, name = self.save_record(sid, title, {"bucket": "Z"})
				self.assertEqual(status, 403, body)
				self.assertNotIn(b"current_version", body)
				self.assertNotIn(OTHER_ORGANIZATION.encode(), body)
				frappe.db.rollback()
				self.assertEqual(frappe.db.get_value(EXPORT_DOCTYPE, name, "bucket"), "A")

	def change_status(self, path, sid, title):
		"""Send the CC-P380 submit or cancel request for the row with this title at its version."""
		name, version = frappe.db.get_value(EXPORT_DOCTYPE, {"title": title}, ["name", "modified"])
		headers = {}
		session = frappe.cache.hget("session", sid) if sid else None
		token = ((session or {}).get("data") or {}).get("csrf_token")
		if token:
			headers["X-Frappe-CSRF-Token"] = token
		status, _unused_headers, body = self.request(
			path,
			sid,
			method="POST",
			data={"doctype": EXPORT_DOCTYPE, "name": name, "version": str(version)},
			headers=headers,
		)
		return status, body, name

	def assert_status_change_guest_denied(self, path):
		status, body, name = self.change_status(path, None, "Own first")
		self.assertEqual(status, 403, body)
		self.assertNotIn(b"Own first", body)
		self.assertEqual(frappe.db.get_value(EXPORT_DOCTYPE, name, "docstatus"), 0)

	def assert_status_change_foreign_data_denied(self, path):
		# The reader has no submit or cancel right. The other organization's row is outside the
		# record rule too. Every refusal answers 403 and leaves the record unchanged.
		for sid, title in (
			(self.reader_sid, "Own first"),
			(self.reader_sid, "Other organization row"),
			(self.privileged_sid, "Other organization row"),
		):
			with self.subTest(title=title, writer=sid == self.privileged_sid):
				status, body, name = self.change_status(path, sid, title)
				self.assertEqual(status, 403, body)
				self.assertNotIn(b"current_version", body)
				self.assertNotIn(OTHER_ORGANIZATION.encode(), body)
				frappe.db.rollback()
				self.assertEqual(frappe.db.get_value(EXPORT_DOCTYPE, name, "docstatus"), 0)

	def test_submit_record_guest_denied(self):
		self.assert_status_change_guest_denied(SUBMIT_PATH)

	def test_submit_record_foreign_data_denied(self):
		self.assert_status_change_foreign_data_denied(SUBMIT_PATH)

	def test_cancel_record_guest_denied(self):
		self.assert_status_change_guest_denied(CANCEL_PATH)

	def test_cancel_record_foreign_data_denied(self):
		self.assert_status_change_foreign_data_denied(CANCEL_PATH)

	def ordered_record(self):
		"""A protected record with two child rows. Only the privileged member may write it (CC-82)."""
		record = frappe.get_doc(
			doctype=PROTECTED_DOCTYPE,
			title="CC82 ordered record",
			entries=[{"entry": "cc82 first row"}, {"entry": "cc82 second row"}],
		).insert()
		frappe.db.commit()
		self.addCleanup(self.remove_fixture, record.doctype, record.name)
		return record

	def reorder_rows(self, sid, record, rows):
		"""Send the versioned row order of CC-82 for the `entries` table of this record."""
		version = frappe.db.get_value(record.doctype, record.name, "modified")
		headers = {}
		session = frappe.cache.hget("session", sid) if sid else None
		token = ((session or {}).get("data") or {}).get("csrf_token")
		if token:
			headers["X-Frappe-CSRF-Token"] = token
		status, _unused_headers, body = self.request(
			REORDER_PATH,
			sid,
			method="POST",
			data={
				"doctype": record.doctype,
				"name": record.name,
				"version": str(version),
				"table": "entries",
				"rows": json.dumps(rows),
			},
			headers=headers,
		)
		return status, body

	def row_order(self, record):
		return frappe.get_all(
			CHILD_DOCTYPE,
			filters={"parent": record.name, "parenttype": record.doctype},
			fields=["name", "entry"],
			order_by="idx asc",
		)

	def test_reorder_rows_guest_denied(self):
		record = self.ordered_record()
		before = self.row_order(record)
		status, body = self.reorder_rows(None, record, [row.name for row in reversed(before)])
		self.assertEqual(status, 403, body)
		self.assertNotIn(b"cc82", body)
		self.assertEqual(self.row_order(record), before)

	def test_reorder_rows_foreign_data_denied(self):
		# The reader has no right on the protected DocType. The order must stay as it was.
		record = self.ordered_record()
		before = self.row_order(record)
		status, body = self.reorder_rows(self.reader_sid, record, [row.name for row in reversed(before)])
		self.assertEqual(status, 403, body)
		self.assertNotIn(b"cc82", body)
		self.assertNotIn(b"current_version", body)
		frappe.db.rollback()
		self.assertEqual(self.row_order(record), before)

	def test_reorder_rows_writer_moves_rows_with_their_fields(self):
		record = self.ordered_record()
		before = self.row_order(record)
		status, body = self.reorder_rows(self.privileged_sid, record, [row.name for row in reversed(before)])
		self.assertEqual(status, 200, body)
		frappe.db.rollback()
		self.assertEqual(self.row_order(record), list(reversed(before)))

		status, body = self.reorder_rows(self.privileged_sid, record, [before[0].name, before[0].name])
		self.assertEqual(status, 400, body)
		frappe.db.rollback()
		self.assertEqual(self.row_order(record), list(reversed(before)))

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
		frappe.cache.setex(key, 60, 119)
		try:
			self.assertEqual(self.export(self.reader_sid)[0], 200)
			self.assertEqual(self.export(self.reader_sid)[0], 429)
			self.assertEqual(self.export(self.privileged_sid)[0], 200)
		finally:
			frappe.cache.delete(key)


class TestOrganizationPackage(ShellHTTPFixture):
	"""CC-29: only a System Manager of the site's own organization receives the delivery package."""

	def request_package(self, sid, organization):
		headers = {}
		session = frappe.cache.hget("session", sid) if sid else None
		token = ((session or {}).get("data") or {}).get("csrf_token")
		if token:
			headers["X-Frappe-CSRF-Token"] = token
		status, response_headers, body = self.request(
			PACKAGE_PATH, sid, method="POST", data={"organization": organization}, headers=headers
		)
		return status, response_headers, body

	def assert_no_package(self, status, response_headers, body):
		self.assertEqual(status, 403, body)
		self.assertNotIn("attachment", str(response_headers.get("Content-Disposition", "")))
		# A ZIP archive starts with these bytes. No part of a package may leave.
		self.assertFalse(body.startswith(b"PK"))
		self.assertNotIn(FOREIGN_PACKAGE_ORGANIZATION.encode(), body)

	def test_organization_package_guest_denied(self):
		self.assert_no_package(
			*self.request_package(None, frappe.conf.get("keycloak_organization_id") or "x")
		)

	def test_organization_package_foreign_data_denied(self):
		# Neither test account is a System Manager. The site's own and another organization are refused.
		own = frappe.conf.get("keycloak_organization_id") or "x"
		for sid in (self.reader_sid, self.privileged_sid):
			for organization in (own, FOREIGN_PACKAGE_ORGANIZATION):
				with self.subTest(organization=organization, privileged=sid == self.privileged_sid):
					self.assert_no_package(*self.request_package(sid, organization))
