# SPDX-License-Identifier: MIT
"""CC-P338 public data protection endpoints over the Frappe request path.

Both endpoints are public reads: the sign-up screen and the legal text pages call them before
sign-in. The security gate pair checks the two refusals that matter for a public read:

- A guest can only read. A write request, or a call to the server-side list helper, is refused
  and opens no list version.
- No caller gets data of a person. A request that names another user gets the same public answer.

Expected results come from task CC-P338 and `contracts/platform_core-identity.openapi.yaml`.
"""

import json
import secrets
from urllib.parse import urlencode

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

from platform_core.privacy import data_protection

COUNTRY_RULE = "/api/method/platform_core.api.data_protection.country_rule"
SUBPROCESSORS = "/api/method/platform_core.api.data_protection.subprocessors"
LIST_HELPER = "/api/method/platform_core.privacy.data_protection.ensure_first_list"
OWNER = "cc-p338-owner@example.test"
OTHER = "cc-p338-other@example.test"


class TestDataProtectionEndpoints(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		for email in (OWNER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"user_type": "Website User",
					"send_welcome_email": 0,
					"new_password": cls.password,
				}
			).insert()
		data_protection.ensure_first_list()
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for email in (OWNER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	def call(self, client, path, method="GET", query=None, body=None):
		kwargs = {
			"path": path + ("?" + urlencode(query) if query else ""),
			"method": method,
			"headers": {"Accept": "application/json", "Content-Type": "application/json"},
		}
		if body is not None:
			kwargs["data"] = json.dumps(body)
		return make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)

	def login(self, user):
		client = get_test_client(use_cookies=True)
		response = self.call(client, "/api/method/login", "POST", body={"usr": user, "pwd": self.password})
		self.assertEqual(response.status_code, 200)
		return client

	def anonymous(self):
		return get_test_client(use_cookies=False)

	def latest_version(self):
		return data_protection.FrappeSubprocessorStore().latest_version()

	# --- country_rule ---

	def test_country_rule_guest_denied(self):
		"""A guest reads the rule but cannot write, and an unknown country is refused."""
		guest = self.anonymous()
		response = self.call(guest, COUNTRY_RULE, query={"country": "GB"})
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"]["law_id"], "UK_GDPR")
		self.assertNotEqual(self.call(guest, COUNTRY_RULE, "POST", body={"country": "GB"}).status_code, 200)
		self.assertEqual(self.call(guest, COUNTRY_RULE, query={"country": "JP"}).status_code, 422)

	def test_country_rule_foreign_data_denied(self):
		"""A request that names another user gets only the public rule, never that user's data."""
		public = self.call(self.anonymous(), COUNTRY_RULE, query={"country": "RU"}).json
		response = self.call(self.login(OTHER), COUNTRY_RULE, query={"country": "RU", "user": OWNER})
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json, public)
		self.assertNotIn(OWNER, response.get_data(as_text=True))
		self.assertEqual(response.json["message"]["warnings"][0]["code"], "DATA_LOCATION_IN_COUNTRY")

	# --- subprocessors ---

	def test_subprocessors_guest_denied(self):
		"""A guest reads the list but cannot open a version through any request."""
		guest = self.anonymous()
		before = self.latest_version()
		response = self.call(guest, SUBPROCESSORS)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"]["list_version"], before)
		self.assertNotEqual(
			self.call(guest, SUBPROCESSORS, "POST", body={"name": "Example"}).status_code, 200
		)
		self.assertNotEqual(self.call(guest, LIST_HELPER, "POST").status_code, 200)
		self.assertEqual(self.latest_version(), before)

	def test_subprocessors_foreign_data_denied(self):
		"""A signed-in user cannot add an entry or read data of another user through the list."""
		public = self.call(self.anonymous(), SUBPROCESSORS).json
		client = self.login(OTHER)
		response = self.call(client, SUBPROCESSORS, query={"user": OWNER})
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json, public)
		self.assertNotIn(OWNER, response.get_data(as_text=True))
		self.assertNotEqual(self.call(client, LIST_HELPER, "POST").status_code, 200)
		self.assertEqual(self.latest_version(), public["message"]["list_version"])
