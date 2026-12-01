"""G-97: who the six customization endpoints refuse (AJA-4046).

Every endpoint refuses a guest. A “Tenant Admin” does not reach data outside its own range: a type
closed to tenants and a workspace of one user. The business rules have their own tests in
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
# A type closed to tenants.
CLOSED_TYPE = "User"
CLOSED_FIELD = "first_name"
# A workspace of one user: not shared.
PRIVATE_PAGE = "CA Ozel Alan"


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
		update_password(HOLDER, PASSWORD)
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

	def login(self):
		client = get_test_client(use_cookies=True)
		headers = {"Accept": "application/json", "Content-Type": "application/json"}
		kwargs = {
			"path": "/api/method/login",
			"method": "POST",
			"headers": headers,
			"data": json.dumps({"usr": HOLDER, "pwd": PASSWORD}),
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
