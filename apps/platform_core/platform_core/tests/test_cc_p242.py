# SPDX-License-Identifier: MIT
"""Exercise the management endpoints and Frappe's real authentication and REST dispatch."""

from hashlib import sha256
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.access import tenant_admin
from platform_core.access.service_scope import ServiceAccountScope
from platform_core.access.tests.base import PASSWORD
from platform_core.setup import panel_roles

API = "/api/method/platform_core.api.access."
ADMIN = "manager242@example.test"
SERVICE = "service242@example.test"
MEMBER = "member242@example.test"
RESOURCE = "/api/resource/ToDo"


class TestScopedKeys(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		panel_roles.ensure()
		for email in (ADMIN, SERVICE, MEMBER):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					doctype="User",
					email=email,
					first_name=email.split("@")[0],
					send_welcome_email=0,
					roles=[{"role": tenant_admin.ROLE}] if email == ADMIN else [],
				).insert()
			update_password(email, PASSWORD)
		cls.shared = (
			frappe.get_doc(doctype="ToDo", description="Shared 242", allocated_to=SERVICE, assigned_by=ADMIN)
			.insert()
			.name
		)
		cls.private = (
			frappe.get_doc(
				doctype="ToDo", description="Private 242", allocated_to=SERVICE, assigned_by=MEMBER
			)
			.insert()
			.name
		)
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete("PLT Service Key", {"owner": ADMIN, "service_user": SERVICE})
		for name in (cls.shared, cls.private):
			frappe.delete_doc("ToDo", name)
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDownClass()

	def setUp(self):
		super().setUp()
		settings = {SERVICE: {"site": self.site, "operations": ["ToDo:read", "ToDo:delete", "User:delete"]}}
		original = ServiceAccountScope.__init__
		self.enterContext(
			patch.object(
				ServiceAccountScope, "__init__", lambda scope, site, conf: original(scope, site, settings)
			)
		)

	def send(self, client, method, path, body=None, secret=None):
		headers = {"Host": self.site, "Accept": "application/json"}
		if secret:
			headers["Authorization"] = f"ServiceKey {secret}"
		kwargs = {"path": path, "method": method, "headers": headers, "json": body}
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def login(self, user):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "POST", "/api/method/login", {"usr": user, "pwd": PASSWORD})
		self.assertEqual(response.status_code, 200)
		return client

	def issue(self, client, operation="ToDo:read"):
		return self.send(
			client, "POST", API + "create_api_key", {"service_user": SERVICE, "operations": [operation]}
		)

	def test_read_only_key_cannot_delete(self):
		admin_client = self.login(ADMIN)
		response = self.issue(admin_client)
		self.assertEqual(response.status_code, 200)
		key = response.json["message"]
		stored = frappe.db.get_value("PLT Service Key", key["name"], "token_hash")
		self.assertEqual(stored, sha256(key["secret"].encode()).hexdigest())
		listed = self.send(admin_client, "GET", API + "list_api_keys")
		self.assertEqual(listed.status_code, 200)
		self.assertNotIn(key["secret"], listed.text)
		self.assertNotIn("token_hash", listed.text)
		self.assertIn(key["name"], listed.text)
		next_page = self.send(admin_client, "GET", API + "list_api_keys?start=1")
		self.assertEqual(next_page.status_code, 200)
		self.assertNotIn(key["name"], next_page.text)
		client = get_test_client(use_cookies=False)
		records = self.send(client, "GET", RESOURCE, secret=key["secret"])
		self.assertEqual(records.status_code, 200)
		self.assertIn(self.shared, records.text)
		self.assertNotIn(self.private, records.text)
		self.assertEqual(
			self.send(client, "GET", RESOURCE + "/" + self.shared, secret=key["secret"]).status_code, 200
		)
		self.assertEqual(
			self.send(client, "GET", RESOURCE + "/" + self.private, secret=key["secret"]).status_code, 403
		)
		self.assertEqual(
			self.send(client, "DELETE", RESOURCE + "/" + self.shared, secret=key["secret"]).status_code, 403
		)
		self.assertTrue(frappe.db.exists("ToDo", self.shared))

	def test_revoked_key_returns_401(self):
		admin_client = self.login(ADMIN)
		key = self.issue(admin_client).json["message"]
		response = self.send(admin_client, "POST", API + "revoke_api_key", {"key_id": key["name"]})
		self.assertEqual(response.status_code, 200)
		repeat = self.send(admin_client, "POST", API + "revoke_api_key", {"key_id": key["name"]})
		self.assertEqual(repeat.status_code, 200)
		events = frappe.get_all(
			"Activity Log",
			filters={"reference_doctype": "PLT Service Key", "reference_name": key["name"], "user": ADMIN},
			pluck="subject",
		)
		self.assertCountEqual(events, ["Service key created", "Service key revoked"])
		client = get_test_client(use_cookies=False)
		self.assertEqual(self.send(client, "GET", RESOURCE, secret=key["secret"]).status_code, 401)

	def test_service_user_and_site_scope_are_required(self):
		admin_client = self.login(ADMIN)
		response = self.send(
			admin_client,
			"POST",
			API + "create_api_key",
			{"service_user": MEMBER, "operations": ["ToDo:read"]},
		)
		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.issue(admin_client, "ToDo:write").status_code, 403)

	def test_delete_key_cannot_read_or_delete_another_managers_record(self):
		admin_client = self.login(ADMIN)
		key = self.issue(admin_client, "ToDo:delete").json["message"]
		client = get_test_client(use_cookies=False)
		self.assertEqual(self.send(client, "GET", RESOURCE, secret=key["secret"]).status_code, 403)
		self.assertEqual(
			self.send(client, "DELETE", RESOURCE + "/" + self.private, secret=key["secret"]).status_code, 403
		)
		self.assertTrue(frappe.db.exists("ToDo", self.private))

	def test_member_cannot_issue_key(self):
		self.assertEqual(self.issue(self.login(MEMBER)).status_code, 403)

	def test_manager_cannot_delegate_missing_permission(self):
		self.assertEqual(self.issue(self.login(ADMIN), "User:delete").status_code, 403)
