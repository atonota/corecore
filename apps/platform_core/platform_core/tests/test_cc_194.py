# SPDX-License-Identifier: MIT
"""CC-194: the list export never lets a spreadsheet run the text of a cell.

Expected behaviour comes from task CC-194:

- CC-194-A: a record with a normal number and a normal title is exported. The number stays a
  number in the file, and the text columns stay text.
- CC-194-B: a record whose text starts with "=" is exported. The text is written with a leading
  apostrophe, so a spreadsheet shows it and does not run it.

Both cases call the real export address through the WSGI application of Frappe, so the session,
the site guard and the permission hooks run on the product path. The test has its own document
type, role and user. Each case reads only its own record through a filter, so the two cases stay
apart. All people and records are made up.
"""

import csv
import io
import json
import secrets
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.shell import list_export

DOCTYPE = "CC194 Export Sample"
ROLE = "CC194 Export Reader"
USER = "cc194.okuyucu@example.test"
# A made-up password for each run. The test user exists only on the test site.
PASSWORD = f"Sahte-{secrets.token_hex(8)}-Dx!"
EXPORT_PATH = "/api/method/platform_core.api.collection.export_list"

NORMAL_TITLE = "Normal title"
NORMAL_CODE = "00123"
NORMAL_QUANTITY = 42
NORMAL_AMOUNT = 1250.5

FORMULA_TITLE = '=HYPERLINK("http://example.test/cc194","Aç")'
FORMULA_CODE = "+1+1"
FORMULA_NOTE = "@SUM(1,2)"
NEGATIVE_QUANTITY = -7


def ensure_sample_doctype() -> None:
	if frappe.db.exists("DocType", DOCTYPE):
		return
	frappe.get_doc(
		doctype="DocType",
		name=DOCTYPE,
		module="Shell",
		custom=1,
		autoname="hash",
		fields=[
			{"fieldname": "sample", "fieldtype": "Data", "label": "Sample"},
			{"fieldname": "title", "fieldtype": "Data", "label": "Title", "in_list_view": 1},
			{"fieldname": "code", "fieldtype": "Data", "label": "Code", "in_list_view": 1},
			# A label is tenant text too, so it must not run as a formula either.
			{"fieldname": "note", "fieldtype": "Data", "label": "=Note"},
			{"fieldname": "quantity", "fieldtype": "Int", "label": "Quantity", "in_list_view": 1},
			{"fieldname": "amount", "fieldtype": "Currency", "label": "Amount", "in_list_view": 1},
		],
		permissions=[{"role": ROLE, "read": 1}],
	).insert()


def ensure_reader() -> None:
	if not frappe.db.exists("Role", ROLE):
		frappe.get_doc(doctype="Role", role_name=ROLE, desk_access=0).insert()
	if not frappe.db.exists("User", USER):
		frappe.get_doc(
			doctype="User",
			email=USER,
			first_name="cc194",
			user_type="Website User",
			send_welcome_email=0,
			roles=[{"role": ROLE}],
		).insert()
	update_password(USER, PASSWORD)


class TestCC194ExportDoesNotRunFormulas(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		ensure_reader()
		ensure_sample_doctype()
		frappe.db.delete(DOCTYPE)
		for values in (
			{
				"sample": "CC-194-A",
				"title": NORMAL_TITLE,
				"code": NORMAL_CODE,
				"quantity": NORMAL_QUANTITY,
				"amount": NORMAL_AMOUNT,
			},
			{
				"sample": "CC-194-B",
				"title": FORMULA_TITLE,
				"code": FORMULA_CODE,
				"note": FORMULA_NOTE,
				"quantity": NEGATIVE_QUANTITY,
			},
		):
			frappe.get_doc(doctype=DOCTYPE, **values).insert()
		frappe.clear_cache()
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		cls.addClassCleanup(cls.remove_samples)

	@staticmethod
	def remove_samples():
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE)
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def send(self, client, method: str, path: str, **kwargs):
		kwargs = {"path": path, "method": method, "base_url": f"http://{frappe.local.site}", **kwargs}
		return make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)

	def export(self, sample: str, fields: list[str]) -> tuple[str, list[list]]:
		"""Export the one record of a sample as the reader. Return the raw text and the read rows."""
		client = get_test_client(use_cookies=True)
		login = self.send(
			client,
			"POST",
			"/api/method/login",
			data=json.dumps({"usr": USER, "pwd": PASSWORD}),
			headers={"Content-Type": "application/json", "Accept": "application/json"},
		)
		self.assertEqual(login.status_code, 200, login.get_data(as_text=True))
		response = self.send(
			client,
			"GET",
			EXPORT_PATH,
			query_string={
				"doctype": DOCTYPE,
				"fields": json.dumps(fields),
				"filters": json.dumps([["sample", "=", sample]]),
			},
		)
		body = response.get_data(as_text=True)
		self.assertEqual(response.status_code, 200, body)
		self.assertTrue(response.headers["Content-Type"].startswith("text/csv"))
		# The file quotes text and leaves numbers bare, so this reader gives back each cell's type.
		rows = list(csv.reader(io.StringIO(body), quoting=csv.QUOTE_NONNUMERIC))
		return body, rows

	def labels(self, *labels: str) -> list[str]:
		"""The column labels in the reader's language. The site may show Turkish labels."""
		language = frappe.db.get_value("User", USER, "language") or frappe.db.get_single_value(
			"System Settings", "language"
		)
		return [frappe._(label, lang=language) for label in labels]

	def test_cc_194_a_number_keeps_its_numeric_type(self):
		body, rows = self.export("CC-194-A", ["title", "code", "quantity", "amount"])

		self.assertEqual(
			rows,
			[self.labels("Title", "Code", "Quantity", "Amount"), [NORMAL_TITLE, NORMAL_CODE, 42.0, 1250.5]],
		)
		quantity, amount = rows[1][2], rows[1][3]
		self.assertIsInstance(quantity, float)
		self.assertIsInstance(amount, float)
		# The numbers are bare in the file. The text columns are quoted, so "00123" keeps its zeros.
		self.assertIn(f'"{NORMAL_TITLE}","{NORMAL_CODE}",42,1250.5', body)
		# No cell of this record starts like a formula, so no cell gets an apostrophe.
		self.assertNotIn("\"'", body)
		# A database driver may give an exact decimal. The export still writes it as a number.
		self.assertEqual(list_export.cell(Decimal("1250.50")), 1250.5)
		self.assertIsInstance(list_export.cell(Decimal("1250.50")), float)
		self.assertEqual(list_export.cell(NORMAL_CODE), NORMAL_CODE)

	def test_cc_194_b_text_starting_with_equals_is_not_run(self):
		body, rows = self.export("CC-194-B", ["title", "code", "note", "quantity"])

		self.assertEqual(
			rows,
			[
				[*self.labels("Title", "Code"), "'=Note", *self.labels("Quantity")],
				["'" + FORMULA_TITLE, "'" + FORMULA_CODE, "'" + FORMULA_NOTE, float(NEGATIVE_QUANTITY)],
			],
		)
		# A negative number is a number, not text, so it gets no apostrophe.
		self.assertIsInstance(rows[1][3], float)
		self.assertNotIn(f'"{FORMULA_TITLE}', body.replace('""', '"'))
		# The guard sits in the export itself, so no cell reaches the CSV writer as a formula.
		for text in (FORMULA_TITLE, FORMULA_CODE, FORMULA_NOTE, "-2+3", "\t=1", "\r=1"):
			with self.subTest(text=text):
				self.assertEqual(list_export.cell(text), "'" + text)
		self.assertEqual(list_export.cell(NEGATIVE_QUANTITY), NEGATIVE_QUANTITY)
		self.assertEqual(list_export.cell("Normal"), "Normal")
