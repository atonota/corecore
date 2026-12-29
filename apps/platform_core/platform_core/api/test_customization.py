"""G-97: who the nine customization endpoints refuse (AJA-4046).

Every endpoint refuses a guest. A “Tenant Admin” does not reach data outside its own range: a type
closed to tenants and a workspace of one user. The term endpoints (CC-P304) refuse a signed-in user
who is not a “Tenant Admin”. The business rules have their own tests in
`platform_core.access.tests.test_customization` and `test_workspace_layout`.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.access import tenant_admin
from platform_core.access.tests.base import PASSWORD

API = "/api/method/platform_core.api.customization."
HOLDER = "ca.yonetici@example.test"
# A signed-in user without the "Tenant Admin" role.
PLAIN = "ca.calisan@example.test"
# A type closed to tenants.
CLOSED_TYPE = "User"
CLOSED_FIELD = "first_name"
# A workspace of one user: not shared.
PRIVATE_PAGE = "CA Ozel Alan"
# CC-P304: a term of the tenant.
TERM = {"language": "tr", "source_text": "CA Example Term", "translated_text": "CA Kiracı Terimi"}


class TestCustomizationEndpoints(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		tenant_admin.ensure_permissions()
		if not frappe.db.exists("User", HOLDER):
			frappe.get_doc(
				doctype="User",
				email=HOLDER,
				first_name="ca.yonetici",
				send_welcome_email=0,
				roles=[{"role": tenant_admin.ROLE}],
			).insert()
		if not frappe.db.exists("User", PLAIN):
			frappe.get_doc(
				doctype="User", email=PLAIN, first_name="ca.calisan", send_welcome_email=0
			).insert()
		update_password(HOLDER, PASSWORD)
		update_password(PLAIN, PASSWORD)
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def setUp(self):
		super().setUp()
		# The test site runs in developer mode. A real site does not.
		developer_mode = patch.object(tenant_admin, "developer_mode", return_value=False)
		developer_mode.start()
		self.addCleanup(developer_mode.stop)
		frappe.set_user("Administrator")
		self.clean()
		frappe.get_doc(
			doctype="Workspace",
			label=PRIVATE_PAGE,
			title=PRIVATE_PAGE,
			public=0,
			for_user="Administrator",
			module="Setup",
			content="[]",
			sequence_id=9000,
		).insert()
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDown()

	@staticmethod
	def clean():
		frappe.db.delete("Workspace", {"name": PRIVATE_PAGE})
		frappe.db.delete("Custom Workspace", {"name": PRIVATE_PAGE})
		frappe.db.delete("Translation", {"source_text": TERM["source_text"]})

	# --- request helpers ---

	def send(self, client, method: str, endpoint: str, **params):
		headers = {"Accept": "application/json"}
		kwargs = {"path": API + endpoint, "method": method, "headers": headers}
		if method == "GET":
			kwargs["query_string"] = params
		else:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(params)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def guest(self):
		return get_test_client(use_cookies=True)

	def login(self, user: str = HOLDER):
		client = get_test_client(use_cookies=True)
		headers = {"Accept": "application/json", "Content-Type": "application/json"}
		kwargs = {
			"path": "/api/method/login",
			"method": "POST",
			"headers": headers,
			"data": json.dumps({"usr": user, "pwd": PASSWORD}),
		}
		response = make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		self.assertEqual(response.status_code, 200)
		return client

	def assert_denied(self, response):
		self.assertEqual(response.status_code, 403, response.data[:300])

	def field_settings(self) -> list:
		# The site's own records of the field. The tests leave them as they are.
		return frappe.get_all(
			"Property Setter",
			filters={"doc_type": CLOSED_TYPE, "field_name": CLOSED_FIELD},
			fields=["name", "property", "value"],
			order_by="name asc",
		)

	def assert_page_unchanged(self):
		self.assertFalse(frappe.db.exists("Custom Workspace", PRIVATE_PAGE))
		self.assertEqual(frappe.db.get_value("Workspace", PRIVATE_PAGE, "is_hidden"), 0)

	# --- field properties ---

	def test_list_field_properties_guest_denied(self):
		self.assert_denied(self.send(self.guest(), "GET", "list_field_properties", doctype=CLOSED_TYPE))

	def test_list_field_properties_foreign_data_denied(self):
		self.assert_denied(self.send(self.login(), "GET", "list_field_properties", doctype=CLOSED_TYPE))

	def field_setting(self, **values) -> dict:
		return {"doctype": CLOSED_TYPE, "fieldname": CLOSED_FIELD, "property": "label", **values}

	def test_set_field_property_guest_denied(self):
		body = self.field_setting(property_value="Ad")
		before = self.field_settings()
		self.assert_denied(self.send(self.guest(), "POST", "set_field_property", **body))
		self.assertEqual(self.field_settings(), before)

	def test_set_field_property_foreign_data_denied(self):
		body = self.field_setting(property_value="Ad")
		before = self.field_settings()
		self.assert_denied(self.send(self.login(), "POST", "set_field_property", **body))
		self.assertEqual(self.field_settings(), before)

	def test_remove_field_property_guest_denied(self):
		before = self.field_settings()
		response = self.send(self.guest(), "POST", "remove_field_property", **self.field_setting())
		self.assert_denied(response)
		self.assertEqual(self.field_settings(), before)

	def test_remove_field_property_foreign_data_denied(self):
		before = self.field_settings()
		response = self.send(self.login(), "POST", "remove_field_property", **self.field_setting())
		self.assert_denied(response)
		self.assertEqual(self.field_settings(), before)

	# --- workspaces ---

	def test_list_workspaces_guest_denied(self):
		self.assert_denied(self.send(self.guest(), "GET", "list_workspaces"))

	def test_list_workspaces_foreign_data_denied(self):
		response = self.send(self.login(), "GET", "list_workspaces")
		self.assertEqual(response.status_code, 200, response.data[:300])
		listed = [row["name"] for row in response.json["message"]["workspaces"]]
		self.assertNotIn(PRIVATE_PAGE, listed)

	def test_set_workspace_layout_guest_denied(self):
		response = self.send(self.guest(), "POST", "set_workspace_layout", workspace=PRIVATE_PAGE, hidden=1)
		self.assert_denied(response)
		self.assert_page_unchanged()

	def test_set_workspace_layout_foreign_data_denied(self):
		response = self.send(self.login(), "POST", "set_workspace_layout", workspace=PRIVATE_PAGE, hidden=1)
		self.assert_denied(response)
		self.assert_page_unchanged()

	def test_reset_workspace_layout_guest_denied(self):
		response = self.send(self.guest(), "POST", "reset_workspace_layout", workspace=PRIVATE_PAGE)
		self.assert_denied(response)
		self.assert_page_unchanged()

	def test_reset_workspace_layout_foreign_data_denied(self):
		response = self.send(self.login(), "POST", "reset_workspace_layout", workspace=PRIVATE_PAGE)
		self.assert_denied(response)
		self.assert_page_unchanged()

	# --- terms (CC-P304) ---

	def add_term(self):
		frappe.get_doc(doctype="Translation", contributed=0, **TERM).insert()

	def term_texts(self) -> list[str]:
		return frappe.get_all(
			"Translation", filters={"source_text": TERM["source_text"]}, pluck="translated_text"
		)

	def test_list_term_overrides_guest_denied(self):
		self.add_term()
		response = self.send(self.guest(), "GET", "list_term_overrides", language="tr")
		self.assert_denied(response)
		self.assertNotIn(TERM["source_text"], response.get_data(as_text=True))

	def test_list_term_overrides_foreign_data_denied(self):
		self.add_term()
		response = self.send(self.login(PLAIN), "GET", "list_term_overrides", language="tr")
		self.assert_denied(response)
		self.assertNotIn(TERM["source_text"], response.get_data(as_text=True))

	def test_set_term_override_guest_denied(self):
		self.assert_denied(self.send(self.guest(), "POST", "set_term_override", **TERM))
		self.assertEqual(self.term_texts(), [])

	def test_set_term_override_foreign_data_denied(self):
		self.add_term()
		body = {**TERM, "translated_text": "CA Degisti"}
		self.assert_denied(self.send(self.login(PLAIN), "POST", "set_term_override", **body))
		self.assertEqual(self.term_texts(), [TERM["translated_text"]])

	def removal(self) -> dict:
		return {"source_text": TERM["source_text"], "language": TERM["language"]}

	def test_remove_term_override_guest_denied(self):
		self.add_term()
		self.assert_denied(self.send(self.guest(), "POST", "remove_term_override", **self.removal()))
		self.assertEqual(self.term_texts(), [TERM["translated_text"]])

	def test_remove_term_override_foreign_data_denied(self):
		self.add_term()
		response = self.send(self.login(PLAIN), "POST", "remove_term_override", **self.removal())
		self.assert_denied(response)
		self.assertEqual(self.term_texts(), [TERM["translated_text"]])
