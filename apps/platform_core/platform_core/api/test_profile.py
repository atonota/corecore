# SPDX-License-Identifier: MIT
"""CC-P245 own profile endpoints over the Frappe request path (G-99).

Each user reads and changes only their own profile and notification settings. A guest gets 403.
A body or query that names another user gets 403, and the other user's record does not change.
The expected results come from task CC-P245 and `contracts/platform_core-identity.openapi.yaml`.
"""

import json
import secrets

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

API = "/api/method/platform_core.api.profile."
OWNER = "cc-p245-owner@example.test"
OTHER = "cc-p245-other@example.test"
PEOPLE = (OWNER, OTHER)


class TestProfileEndpoints(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		for email in PEOPLE:
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True, ignore_permissions=True)
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"language": "en",
					"user_type": "Website User",
					"send_welcome_email": 0,
					"new_password": cls.password,
				}
			).insert(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for email in PEOPLE:
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True, ignore_permissions=True)
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		for email in PEOPLE:
			frappe.db.set_value("User", email, {"language": "en", "first_name": "Sample"})
			frappe.db.delete("Notification Settings", {"name": email})
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def send(self, client, method, endpoint, *, body=None, query=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": API + endpoint, "method": method, "headers": headers, "base_url": self.base_url()}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		if query:
			kwargs["query_string"] = query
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
				"base_url": self.base_url(),
				"headers": {"Accept": "application/json", "Content-Type": "application/json"},
				"data": json.dumps({"usr": user, "pwd": self.password}),
			},
			site=frappe.local.site,
		)
		self.assertEqual(response.status_code, 200)
		return client

	@staticmethod
	def base_url():
		"""CC-68 site routing answers only to a registered host. The site's own name is one."""
		return f"http://{frappe.local.site}/"

	def anonymous(self):
		return get_test_client(use_cookies=False)

	# --- the task's acceptance criteria ---

	def test_language_change_is_saved_on_the_user(self):
		"""CC-P245-A: the new language is in the user record."""
		response = self.send(self.login(OWNER), "POST", "update_my_profile", body={"language": "tr"})

		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:500])
		self.assertEqual(response.json["message"]["language"], "tr")
		self.assertEqual(frappe.db.get_value("User", OWNER, "language"), "tr")
		self.assertEqual(frappe.db.get_value("User", OTHER, "language"), "en")

	def test_email_change_is_refused(self):
		"""CC-P245-B: the server refuses an e-mail change. Nothing in the body is saved."""
		response = self.send(
			self.login(OWNER),
			"POST",
			"update_my_profile",
			body={"email": "cc-p245-new@example.test", "language": "tr"},
		)

		self.assertEqual(response.status_code, 400)
		self.assertEqual(response.json["exc_type"], "EmailChangeNotAllowed")
		self.assertTrue(frappe.db.exists("User", OWNER))
		self.assertFalse(frappe.db.exists("User", "cc-p245-new@example.test"))
		self.assertEqual(frappe.db.get_value("User", OWNER, "language"), "en")

	# --- security gate pairs ---

	def test_get_my_profile_guest_denied(self):
		response = self.send(self.anonymous(), "GET", "get_my_profile")
		self.assertEqual(response.status_code, 403)

	def test_get_my_profile_foreign_data_denied(self):
		"""A query naming another user gets 403 and none of that user's data."""
		response = self.send(self.login(OWNER), "GET", "get_my_profile", query={"user": OTHER})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn(OTHER, response.get_data(as_text=True))

	def test_update_my_profile_guest_denied(self):
		response = self.send(self.anonymous(), "POST", "update_my_profile", body={"language": "tr"})
		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.get_value("User", OWNER, "language"), "en")

	def test_update_my_profile_foreign_data_denied(self):
		"""CC-P245-C: changing another person's profile gets 403. The other record does not change."""
		response = self.send(
			self.login(OWNER), "POST", "update_my_profile", body={"user": OTHER, "language": "tr"}
		)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.get_value("User", OTHER, "language"), "en")
		self.assertEqual(frappe.db.get_value("User", OWNER, "language"), "en")

	def test_get_my_notification_settings_guest_denied(self):
		response = self.send(self.anonymous(), "GET", "get_my_notification_settings")
		self.assertEqual(response.status_code, 403)

	def test_get_my_notification_settings_foreign_data_denied(self):
		response = self.send(self.login(OWNER), "GET", "get_my_notification_settings", query={"user": OTHER})

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Notification Settings", OTHER))

	def test_update_my_notification_settings_guest_denied(self):
		response = self.send(
			self.anonymous(), "POST", "update_my_notification_settings", body={"enable_email_mention": False}
		)
		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Notification Settings", OWNER))

	def test_update_my_notification_settings_foreign_data_denied(self):
		"""The owner's own change works. The same change aimed at another user gets 403."""
		owner = self.login(OWNER)
		own = self.send(
			owner, "POST", "update_my_notification_settings", body={"enable_email_mention": False}
		)
		self.assertEqual(own.status_code, 200, own.get_data(as_text=True)[:500])
		self.assertFalse(own.json["message"]["enable_email_mention"])

		response = self.send(
			owner,
			"POST",
			"update_my_notification_settings",
			body={"user": OTHER, "enable_email_mention": False},
		)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Notification Settings", OTHER))
