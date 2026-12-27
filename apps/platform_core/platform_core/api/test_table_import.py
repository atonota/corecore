# SPDX-License-Identifier: MIT
"""CC-193 table import preview over the Frappe request path.

A guest gets 403. A user without the create permission on the document type gets 403.
A column for a field the user may not write is refused. The preview never writes a record.
The expected results come from task CC-193 and `contracts/platform_core-table-import.openapi.yaml`.
"""

import base64
import json
import secrets

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

API = "/api/method/platform_core.api.table_import.preview_table"
DOCTYPE = "Table Import Test Record"
ROLE = "Table Import Test Creator"
IMPORTER = "table-import-creator@example.test"
OTHER = "table-import-other@example.test"


def make_doctype():
	if frappe.db.exists("DocType", DOCTYPE):
		return
	frappe.get_doc(
		{
			"doctype": "DocType",
			"name": DOCTYPE,
			"module": "Shell",
			"custom": 1,
			"fields": [
				{"fieldname": "subject", "fieldtype": "Data", "label": "Subject", "reqd": 1},
				{"fieldname": "quantity", "fieldtype": "Int", "label": "Quantity"},
				{"fieldname": "private_note", "fieldtype": "Data", "label": "Private note", "permlevel": 1},
			],
			# Level 1 has no permission row, so nobody but the Administrator may write `private_note`.
			"permissions": [{"role": ROLE, "read": 1, "write": 1, "create": 1}],
		}
	).insert()


class TestTableImportEndpoint(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		if not frappe.db.exists("Role", ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert()
		make_doctype()
		for email, roles in ((IMPORTER, [{"role": ROLE}]), (OTHER, [])):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"user_type": "System User",
					"send_welcome_email": 0,
					"roles": roles,
					"new_password": cls.password,
				}
			).insert()
		frappe.db.delete(DOCTYPE)
		frappe.db.commit()
		frappe.clear_cache()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE)
		for email in (IMPORTER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	def preview(self, client, content, doctype=DOCTYPE, **payload):
		body = {"doctype": doctype, **payload}
		if content is not None:
			body["content"] = content
		kwargs = {
			"path": API,
			"method": "POST",
			"headers": {"Accept": "application/json", "Content-Type": "application/json"},
			"data": json.dumps(body),
		}
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)
		finally:
			frappe.db.rollback()

	def login(self, user):
		client = get_test_client(use_cookies=True)
		response = make_request(
			client.open,
			args=(),
			kwargs={
				"path": "/api/method/login",
				"method": "POST",
				"headers": {"Accept": "application/json", "Content-Type": "application/json"},
				"data": json.dumps({"usr": user, "pwd": self.password}),
			},
			site=frappe.local.site,
		)
		self.assertEqual(response.status_code, 200)
		return client

	def record_count(self):
		return frappe.db.count(DOCTYPE)

	# --- security gate pairs ---

	def test_preview_table_guest_denied(self):
		response = self.preview(get_test_client(use_cookies=False), "Subject\nGuest row\n")

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.record_count(), 0)

	def test_preview_table_foreign_data_denied(self):
		"""A user without the create permission gets 403. A field the user may not write is refused."""
		denied = self.preview(self.login(OTHER), "Subject\nOther row\n")
		self.assertEqual(denied.status_code, 403)
		self.assertNotIn("Other row", denied.get_data(as_text=True))

		refused = self.preview(self.login(IMPORTER), "Subject,Private note\nOwn row,hidden\n")
		self.assertEqual(refused.status_code, 200)
		preview = refused.json["message"]
		self.assertFalse(preview["valid"])
		self.assertEqual(
			[(error["row"], error["column"]) for error in preview["errors"]], [(0, "Private note")]
		)
		self.assertNotIn("private_note", preview["rows"][0]["values"])
		self.assertEqual(self.record_count(), 0)

	def test_unknown_doctype_is_denied(self):
		response = self.preview(self.login(IMPORTER), "Subject\nRow\n", doctype="Table Import Missing")

		self.assertEqual(response.status_code, 403)

	# --- behaviour ---

	def test_three_matching_rows_are_valid_and_nothing_is_written(self):
		response = self.preview(self.login(IMPORTER), "Subject,Quantity\nFirst,1\nSecond,2\nThird,3\n")

		self.assertEqual(response.status_code, 200)
		preview = response.json["message"]
		self.assertTrue(preview["valid"])
		self.assertEqual([row["row"] for row in preview["rows"]], [1, 2, 3])
		self.assertEqual(preview["written"], 0)
		self.assertEqual(self.record_count(), 0)

	def test_wrong_type_in_second_row_is_reported_and_nothing_is_written(self):
		response = self.preview(self.login(IMPORTER), "Subject,Quantity\nFirst,1\nSecond,two\nThird,3\n")

		self.assertEqual(response.status_code, 200)
		preview = response.json["message"]
		self.assertFalse(preview["valid"])
		self.assertEqual([(error["row"], error["column"]) for error in preview["errors"]], [(2, "Quantity")])
		self.assertEqual(self.record_count(), 0)

	def test_windows_1254_bytes_are_detected_over_the_request_path(self):
		"""CC-P331: the file bytes are sent in base64. A guest gets 403 for bytes too."""
		encoded_file = base64.b64encode("Subject;Quantity\nŞule ağacı;2\n".encode("cp1254")).decode("ascii")  # noqa: RUF001

		guest = self.preview(get_test_client(use_cookies=False), None, content_base64=encoded_file)
		self.assertEqual(guest.status_code, 403)

		response = self.preview(self.login(IMPORTER), None, content_base64=encoded_file)
		self.assertEqual(response.status_code, 200)
		preview = response.json["message"]
		self.assertTrue(preview["valid"])
		self.assertEqual(preview["encoding"]["name"], "windows-1254")
		self.assertEqual(preview["rows"][0]["values"]["subject"], "Şule ağacı")  # noqa: RUF001
		self.assertEqual(self.record_count(), 0)
