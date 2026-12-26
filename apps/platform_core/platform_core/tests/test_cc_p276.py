# SPDX-License-Identifier: MIT
"""CC-P276: the list export picks the column delimiter and the decimal mark from the user's region.

Expected behaviour comes from task CC-P276 and contracts/platform_core-collection.openapi.yaml:

- CC-P276-A: a tr-TR user exports a list with the amount 1234,5. The columns are split by a
  semicolon and the amount is written as "1234,5".
- CC-P276-B: the request sends bom=true. The file starts with the bytes EF BB BF.
- CC-P276-C: an en-GB user exports the same list. The columns are split by a comma and the
  decimal mark is a dot.
- CC-P276-D: a text that starts with "=1+1" is exported. The cell still starts with an apostrophe.

Every case calls the real export address through the WSGI application of Frappe, so the session,
the site guard and the permission hooks run on the product path. The test has its own document
type, role and users. Each case reads only its own record through a filter. All people and
records are made up.
"""

import json
import secrets

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

DOCTYPE = "CCP276 Export Sample"
ROLE = "CCP276 Export Reader"
TURKISH_USER = "ccp276.tr@example.test"
BRITISH_USER = "ccp276.gb@example.test"
LANGUAGES = {TURKISH_USER: "tr-TR", BRITISH_USER: "en-GB"}
# A made-up password for each run. The test users exist only on the test site.
PASSWORD = f"Sahte-{secrets.token_hex(8)}-Px!"
EXPORT_PATH = "/api/method/platform_core.api.collection.export_list"
UTF8_BOM = b"\xef\xbb\xbf"

AMOUNT = 1234.5
AMOUNT_TITLE = "Şirket ödemesi"
FORMULA_TITLE = "=1+1"


def ensure_language(code: str, name: str) -> None:
	if not frappe.db.exists("Language", code):
		frappe.get_doc(doctype="Language", language_code=code, language_name=name, enabled=1).insert()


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
			{"fieldname": "amount", "fieldtype": "Float", "label": "Amount", "in_list_view": 1},
		],
		permissions=[{"role": ROLE, "read": 1}],
	).insert()


def ensure_reader(user: str) -> None:
	if not frappe.db.exists("User", user):
		frappe.get_doc(
			doctype="User",
			email=user,
			first_name=user.split("@")[0],
			user_type="Website User",
			send_welcome_email=0,
			roles=[{"role": ROLE}],
		).insert()
	frappe.db.set_value("User", user, "language", LANGUAGES[user])
	update_password(user, PASSWORD)


class TestCCP276RegionalListExport(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		ensure_language("tr-TR", "Türkçe (Türkiye)")
		ensure_language("en-GB", "English (United Kingdom)")
		if not frappe.db.exists("Role", ROLE):
			frappe.get_doc(doctype="Role", role_name=ROLE, desk_access=0).insert()
		for user in LANGUAGES:
			ensure_reader(user)
		ensure_sample_doctype()
		frappe.db.delete(DOCTYPE)
		for sample, title in (("CC-P276-AMOUNT", AMOUNT_TITLE), ("CC-P276-D", FORMULA_TITLE)):
			frappe.get_doc(doctype=DOCTYPE, sample=sample, title=title, amount=AMOUNT).insert()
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

	def export(self, user: str, sample: str, **options) -> bytes:
		"""Export the one record of a sample as `user`. Return the raw bytes of the file."""
		client = get_test_client(use_cookies=True)
		login = self.send(
			client,
			"POST",
			"/api/method/login",
			data=json.dumps({"usr": user, "pwd": PASSWORD}),
			headers={"Content-Type": "application/json", "Accept": "application/json"},
		)
		self.assertEqual(login.status_code, 200, login.get_data(as_text=True))
		response = self.send(
			client,
			"GET",
			EXPORT_PATH,
			query_string={
				"doctype": DOCTYPE,
				"fields": json.dumps(["title", "amount"]),
				"filters": json.dumps([["sample", "=", sample]]),
				**options,
			},
		)
		body = response.get_data()
		self.assertEqual(response.status_code, 200, body)
		self.assertTrue(response.headers["Content-Type"].startswith("text/csv"))
		self.assertIn("attachment", response.headers["Content-Disposition"])
		return body

	def test_cc_p276_a_turkish_region_uses_semicolon_and_decimal_comma(self):
		body = self.export(TURKISH_USER, "CC-P276-AMOUNT")

		data_row = body.decode("utf-8").splitlines()[1]
		self.assertEqual(data_row, f'"{AMOUNT_TITLE}";1234,5')
		self.assertNotIn(b",", body.splitlines()[0])
		self.assertFalse(body.startswith(UTF8_BOM))

	def test_cc_p276_b_bom_true_starts_the_file_with_utf8_bom(self):
		body = self.export(TURKISH_USER, "CC-P276-AMOUNT", bom="true")

		self.assertTrue(body.startswith(UTF8_BOM), body[:8])
		self.assertEqual(body[len(UTF8_BOM) :].decode("utf-8").splitlines()[1], f'"{AMOUNT_TITLE}";1234,5')

	def test_cc_p276_c_british_region_uses_comma_and_decimal_dot(self):
		body = self.export(BRITISH_USER, "CC-P276-AMOUNT")

		self.assertEqual(body.decode("utf-8").splitlines()[1], f'"{AMOUNT_TITLE}",1234.5')
		self.assertNotIn(b";", body)

	def test_cc_p276_d_formula_text_keeps_the_apostrophe(self):
		for user, delimiter in ((TURKISH_USER, ";"), (BRITISH_USER, ",")):
			with self.subTest(user=user):
				body = self.export(user, "CC-P276-D", bom="true")
				data_row = body[len(UTF8_BOM) :].decode("utf-8").splitlines()[1]
				self.assertTrue(data_row.startswith('"\'=1+1"'), data_row)
				self.assertEqual(data_row.split(delimiter)[0], '"\'=1+1"')

	def test_cc_p276_explicit_options_override_the_region(self):
		body = self.export(TURKISH_USER, "CC-P276-AMOUNT", delimiter="\t", decimal_separator=".")

		self.assertEqual(body.decode("utf-8").splitlines()[1], f'"{AMOUNT_TITLE}"\t1234.5')

	def test_cc_p276_delimiter_equal_to_decimal_mark_is_refused(self):
		client = get_test_client(use_cookies=True)
		self.send(
			client,
			"POST",
			"/api/method/login",
			data=json.dumps({"usr": BRITISH_USER, "pwd": PASSWORD}),
			headers={"Content-Type": "application/json", "Accept": "application/json"},
		)
		response = self.send(
			client,
			"GET",
			EXPORT_PATH,
			query_string={"doctype": DOCTYPE, "delimiter": ",", "decimal_separator": ","},
		)
		self.assertEqual(response.status_code, 400, response.get_data(as_text=True))

	def test_cc_p276_invoice_and_list_share_one_writer(self):
		from platform_core.invoice_export import CsvLayout, CsvTableWriter

		semicolon = CsvTableWriter(CsvLayout(delimiter=";", decimal_separator=",", bom=True))
		self.assertEqual(
			semicolon.encode([["=1+1", 1234.5]]),
			UTF8_BOM + b"'=1+1;1234,5\r\n",
		)
