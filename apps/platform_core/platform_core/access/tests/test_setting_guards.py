"""G-97: what the three guards do to the other users of a site (AJA-2966). Written before the code (D-2).

Decision: AJA-2961, document “karar”. The fifteen cases of that document are the tests below.

1. ERPNext and HRMS write field settings when a settings record is saved
   (`erpnext/utilities/naming.py`, `selling_settings.py`, `payroll_settings.py`, `company.py`).
   `guard_property_setter` lets six harmless properties pass when server code writes them. The
   permission level of a field stays closed on every path.
2. `guard_workspace` does not change: a desk user who is no System Manager makes no private page.
3. `guard_custom_field` does not change: such a user saves no “Inventory Dimension”.

“HR Settings” and “Payroll Settings” belong to HRMS. The test site of platform_core has no HRMS,
so those tests run on the test site of hrms_tr and are skipped elsewhere.
"""

import json
from unittest.mock import patch
from urllib.parse import quote

import frappe
from frappe.custom.doctype.property_setter.property_setter import (
	delete_property_setter,
	make_property_setter,
)
from frappe.permissions import add_permission, update_permission_property
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.access import customization, tenant_admin
from platform_core.access.tests.base import PASSWORD

# A plain role, as a tenant makes them: no desk access.
ROLE = "SG Ayar Rolu"
USER = "sg.ayar@example.test"
# A plain role that may write “Property Setter” records through the REST API.
SETTER_ROLE = "SG Kayit Rolu"
SETTER_USER = "sg.kayit@example.test"
# A desk user who is no System Manager. “Desk User” may make its own workspace in Frappe.
DESK_USER = "sg.masa@example.test"
DESK_ROLE = "Desk User"
SETTINGS = ("HR Settings", "Selling Settings", "Payroll Settings", "Company", "Inventory Dimension")
HRMS_SETTINGS = ("HR Settings", "Payroll Settings")
COMPANY = "SG Test Sirket"
# hrms_tr sets the level of this field to 1 (`04_property_setter.json`).
PERSONAL_TYPE = "Employee"
PERSONAL_FIELD = "date_of_birth"
PERSONAL_SETTER = f"{PERSONAL_TYPE}-{PERSONAL_FIELD}-permlevel"
# A plain field of the same type: not required and at level 0.
PLAIN_FIELD = "middle_name"
PLAIN_SETTER = f"{PERSONAL_TYPE}-{PLAIN_FIELD}-hidden"
# The two values ERPNext writes (`selling_settings.py`, lines 169 and 178).
CODE_TYPE = "Sales Invoice Item"
CODE_FIELD = "discount_account"
CODE_SETTER = f"{CODE_TYPE}-{CODE_FIELD}-mandatory_depends_on"
DIMENSION = "SG Boyut"
DIMENSION_FIELD = "sg_boyut"
DIMENSION_TARGET = "Sales Partner Type"
PAGE = "SG Ozel Alan"
NEW_PAGE = "/api/method/frappe.desk.doctype.workspace.workspace.new_page"
SIX = {"hidden", "print_hide", "reqd", "read_only", "precision", "mandatory_depends_on"}


def _role(name: str) -> None:
	if not frappe.db.exists("Role", name):
		frappe.get_doc(doctype="Role", role_name=name, desk_access=0).insert()


def _user(email: str, roles: list[str]) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			doctype="User",
			email=email,
			first_name=email.split("@")[0],
			send_welcome_email=0,
			roles=[{"role": role} for role in roles],
		).insert(ignore_permissions=True)
	update_password(email, PASSWORD)


def _grant(doctype: str, role: str) -> None:
	"""Read, write and create at level 0, as a System Manager would give them in the role editor."""
	if not frappe.db.exists("DocType", doctype):
		return
	add_permission(doctype, role, 0)
	for right in ("write", "create", "delete"):
		update_permission_property(doctype, role, 0, right, 1)


def _has_hrms() -> bool:
	return "hrms" in frappe.get_installed_apps()


class TestSettingGuards(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		_role(ROLE)
		_role(SETTER_ROLE)
		_user(USER, [ROLE])
		_user(SETTER_USER, [SETTER_ROLE])
		_user(DESK_USER, [DESK_ROLE])
		for doctype in SETTINGS:
			_grant(doctype, ROLE)
		_grant("Property Setter", SETTER_ROLE)
		if not frappe.db.exists("Company", COMPANY):
			# The company row is written directly, as the other access tests do (`base.ensure_company`).
			company = frappe.get_doc(
				doctype="Company",
				company_name=COMPANY,
				abbr="SGT",
				default_currency="TRY",
				country="Türkiye",
				valuation_method="FIFO",
			)
			company.name = COMPANY
			company.db_insert()
		# The record hrms_tr installs. A site without hrms_tr gets the same record for the tests.
		cls.made_personal_setter = not frappe.db.exists("Property Setter", PERSONAL_SETTER)
		if cls.made_personal_setter:
			make_property_setter(
				PERSONAL_TYPE, PERSONAL_FIELD, "permlevel", 1, "Int", validate_fields_for_doctype=False
			)
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls.clean()
		for role in (ROLE, SETTER_ROLE):
			frappe.db.delete("Custom DocPerm", {"role": role})
		if cls.made_personal_setter:
			frappe.db.delete("Property Setter", {"name": PERSONAL_SETTER})
		frappe.db.delete("Company", {"name": COMPANY})
		frappe.clear_cache()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDownClass()

	@staticmethod
	def clean():
		frappe.db.delete(
			"Property Setter", {"name": ("in", [PLAIN_SETTER, f"{PERSONAL_TYPE}-main-read_only"])}
		)
		if frappe.db.exists("DocType", "Inventory Dimension"):
			frappe.db.delete("Inventory Dimension", {"name": DIMENSION})
		frappe.db.delete("Custom Field", {"fieldname": DIMENSION_FIELD})
		frappe.db.delete("Workspace", {"title": PAGE})
		frappe.clear_cache()

	def setUp(self):
		super().setUp()
		# The test site runs in developer mode. There `guard_workspace` refuses every write with
		# another message, so the rule under test would not be reached.
		patcher = patch.object(tenant_admin, "developer_mode", return_value=False)
		patcher.start()
		self.addCleanup(patcher.stop)
		frappe.set_user("Administrator")
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDown()

	# --- request helpers ---

	def send(self, client, method: str, path: str, body=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": path, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def login(self, user: str):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "POST", "/api/method/login", body={"usr": user, "pwd": PASSWORD})
		self.assertEqual(response.status_code, 200)
		return client

	def save(self, client, doctype: str, name: str | None = None):
		"""Saves a record as the form does, with no changed value."""
		path = f"/api/resource/{quote(doctype)}/{quote(name or doctype)}"
		return self.send(client, "PUT", path, body={})

	def setter(self, name: str):
		return frappe.db.get_value("Property Setter", name, "value")

	def setter_body(self, **values) -> dict:
		body = {
			"doctype_or_field": "DocField",
			"doc_type": PERSONAL_TYPE,
			"field_name": PLAIN_FIELD,
			"property": "hidden",
			"value": "1",
			"property_type": "Check",
		}
		body.update(values)
		return body

	def require_hrms(self):
		if not _has_hrms():
			self.skipTest("HRMS is not installed on this site. Run the module on the hrms_tr test site.")

	# --- cases 1 to 5: a settings record of ERPNext and HRMS is saved by a plain role ---

	def test_plain_role_saves_hr_settings(self):
		self.require_hrms()
		setter = f"{PERSONAL_TYPE}-naming_series-hidden"
		frappe.db.delete("Property Setter", {"name": setter})
		client = self.login(USER)
		response = self.save(client, "HR Settings")
		self.assertEqual(response.status_code, 200, response.json)
		self.assertTrue(frappe.db.exists("Property Setter", setter))

	def test_plain_role_saves_hr_settings_twice(self):
		# Frappe deletes the old record before it writes the new one (`PropertySetter.validate`).
		self.require_hrms()
		client = self.login(USER)
		for turn in ("first", "second"):
			with self.subTest(turn=turn):
				response = self.save(client, "HR Settings")
				self.assertEqual(response.status_code, 200, response.json)
		self.assertTrue(frappe.db.exists("Property Setter", f"{PERSONAL_TYPE}-naming_series-hidden"))

	def test_plain_role_saves_selling_settings(self):
		# The record writes `mandatory_depends_on` with one of its two fixed values.
		client = self.login(USER)
		response = self.save(client, "Selling Settings")
		self.assertEqual(response.status_code, 200, response.json)
		self.assertTrue(frappe.db.exists("Property Setter", CODE_SETTER))
		self.assertIn(self.setter(CODE_SETTER), (None, "", "eval: doc.discount_amount"))

	def test_plain_role_saves_payroll_settings(self):
		self.require_hrms()
		client = self.login(USER)
		response = self.save(client, "Payroll Settings")
		self.assertEqual(response.status_code, 200, response.json)
		self.assertTrue(frappe.db.exists("Property Setter", "Salary Slip-rounded_total-hidden"))

	def test_plain_role_saves_a_company(self):
		# Not through the REST API: a first save of ERPNext builds a chart of accounts and
		# warehouses, and an empty test site has no data for them. The flag below skips that step
		# and a request cannot set it. The save still checks the write right of the user.
		setter = "Purchase Receipt-provisional_expense_account-hidden"
		frappe.db.delete("Property Setter", {"name": setter})
		frappe.set_user(USER)
		frappe.local.flags.ignore_chart_of_accounts = True
		self.addCleanup(frappe.local.flags.pop, "ignore_chart_of_accounts", None)
		frappe.get_doc("Company", COMPANY).save()
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Property Setter", setter))

	# --- cases 6 to 10: what server code still does not write ---

	def test_server_code_does_not_write_a_permission_level(self):
		frappe.set_user(USER)
		with self.assertRaises(frappe.PermissionError):
			make_property_setter(
				PERSONAL_TYPE, PERSONAL_FIELD, "permlevel", 0, "Int", validate_fields_for_doctype=False
			)
		frappe.set_user("Administrator")
		self.assertEqual(self.setter(PERSONAL_SETTER), "1")

	def test_server_code_does_not_delete_a_permission_level(self):
		frappe.set_user(USER)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Property Setter", PERSONAL_SETTER, ignore_permissions=True, force=True)
		# The step Frappe runs before it writes a new record.
		with self.assertRaises(frappe.PermissionError):
			delete_property_setter(PERSONAL_TYPE, "permlevel", PERSONAL_FIELD)
		frappe.set_user("Administrator")
		self.assertEqual(self.setter(PERSONAL_SETTER), "1")

	def test_server_code_does_not_write_a_setting_of_the_type(self):
		frappe.set_user(USER)
		with self.assertRaises(frappe.PermissionError):
			make_property_setter(
				PERSONAL_TYPE,
				None,
				"read_only",
				1,
				"Check",
				for_doctype=True,
				validate_fields_for_doctype=False,
			)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Property Setter", f"{PERSONAL_TYPE}-main-read_only"))

	def test_server_code_does_not_write_another_expression(self):
		before = self.setter(CODE_SETTER)
		frappe.set_user(USER)
		for expression in ("eval: 1", "eval:doc.discount_amount or frappe.boot", "doc.discount_amount"):
			with self.subTest(expression=expression), self.assertRaises(frappe.PermissionError):
				make_property_setter(
					CODE_TYPE,
					CODE_FIELD,
					"mandatory_depends_on",
					expression,
					"Code",
					validate_fields_for_doctype=False,
				)
		frappe.set_user("Administrator")
		self.assertEqual(self.setter(CODE_SETTER), before)

	def test_server_code_does_not_write_a_record_of_a_fixture_file(self):
		key = (PERSONAL_TYPE, PLAIN_FIELD, "hidden")
		frappe.set_user(USER)
		with patch.object(customization, "fixture_keys", return_value=frozenset({key})):
			with self.assertRaises(frappe.PermissionError):
				make_property_setter(*key, 1, "Check", validate_fields_for_doctype=False)
		self.assertFalse(frappe.db.exists("Property Setter", PLAIN_SETTER))
		# The same record passes when no fixture file names it: the refusal above is the fixture rule.
		make_property_setter(*key, 1, "Check", validate_fields_for_doctype=False)
		frappe.set_user("Administrator")
		self.assertEqual(self.setter(PLAIN_SETTER), "1")

	# --- cases 11 and 12: the REST API does not carry the flag ---

	def test_flags_in_a_rest_body_do_not_open_the_guard(self):
		client = self.login(SETTER_USER)
		body = self.setter_body(flags={"ignore_permissions": 1})
		for path in ("/api/resource/", "/api/v2/document/"):
			with self.subTest(path=path):
				response = self.send(client, "POST", path + quote("Property Setter"), body=body)
				self.assertEqual(response.status_code, 403, response.json)
				self.assertFalse(frappe.db.exists("Property Setter", PLAIN_SETTER))

	def test_rest_record_without_the_flag_is_refused(self):
		client = self.login(SETTER_USER)
		for path in ("/api/resource/", "/api/v2/document/"):
			with self.subTest(path=path):
				response = self.send(client, "POST", path + quote("Property Setter"), body=self.setter_body())
				self.assertEqual(response.status_code, 403, response.json)
				self.assertFalse(frappe.db.exists("Property Setter", PLAIN_SETTER))

	# --- case 13: the list of properties ---

	def test_server_code_writes_exactly_six_properties(self):
		self.assertEqual(set(customization.SERVER_PROPERTIES), SIX)
		self.assertEqual(len(customization.SERVER_PROPERTIES), 6)
		self.assertNotIn("permlevel", customization.SERVER_PROPERTIES)

	# --- case 14: `guard_workspace` stays as it is ---

	def test_desk_user_makes_no_private_workspace(self):
		# Frappe itself would let the user make the page, so the refusal is the guard's.
		self.assertTrue(frappe.has_permission("Workspace", "create", user=DESK_USER))
		self.assertNotIn("System Manager", frappe.get_roles(DESK_USER))
		client = self.login(DESK_USER)
		page = {
			"title": PAGE,
			"label": PAGE,
			"public": 0,
			"for_user": DESK_USER,
			"module": "Setup",
			"content": "[]",
		}
		response = self.send(client, "POST", NEW_PAGE, body={"new_page": page})
		self.assertEqual(response.status_code, 403, response.json)
		self.assertFalse(frappe.db.exists("Workspace", {"title": PAGE}))

	# --- case 15: `guard_custom_field` stays as it is ---

	def test_plain_role_saves_no_inventory_dimension(self):
		client = self.login(USER)
		body = {"dimension_name": DIMENSION, "reference_document": DIMENSION_TARGET}
		response = self.send(client, "POST", "/api/resource/" + quote("Inventory Dimension"), body=body)
		self.assertEqual(response.status_code, 403, response.json)
		self.assertFalse(frappe.db.exists("Inventory Dimension", DIMENSION))
		self.assertFalse(frappe.db.exists("Custom Field", {"fieldname": DIMENSION_FIELD}))
