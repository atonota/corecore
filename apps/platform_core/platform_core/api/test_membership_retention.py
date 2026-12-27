# SPDX-License-Identifier: MIT
"""CC-P348: who may run the ended membership cleanup over HTTP.

A guest and a signed-in user without the System Manager role get 403, and the old membership stays.
A System Manager may run it, although nobody can edit a membership record by hand (CC-P346).
The retention rules have their own tests in `platform_core.tests.test_cc_p348`.
"""

import json
import secrets

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import add_months, get_test_client, now_datetime

API = "/api/method/platform_core.api.membership_retention.anonymize_ended_memberships"
DOCTYPE = "PLT Organization Membership"
PLAIN = "retention-plain@example.test"
MANAGER = "retention-manager@example.test"
MEMBER = "retention-member@example.test"
PEOPLE = {PLAIN: [], MANAGER: [{"role": "System Manager"}], MEMBER: []}
RECORD = "cc-p348-old-membership"


class TestMembershipRetentionEndpoint(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		for email, roles in PEOPLE.items():
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"send_welcome_email": 0,
					"new_password": cls.password,
					"roles": roles,
				}
			).insert()
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE, {"name": RECORD})
		for email in PEOPLE:
			frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE, {"name": RECORD})
		# Only identity-sync writes this record through the controller. The test writes its row directly.
		frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"name": RECORD,
				"organization": "cc-p348-organization",
				"user": MEMBER,
				"status": "ended",
				"ended_on": add_months(now_datetime(), -36),
			}
		).db_insert()
		frappe.db.commit()

	def send(self, client, path: str, body: dict):
		kwargs = {
			"path": path,
			"method": "POST",
			"headers": {"Accept": "application/json", "Content-Type": "application/json"},
			"data": json.dumps(body),
		}
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)
		finally:
			frappe.db.rollback()

	def login(self, user: str):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "/api/method/login", {"usr": user, "pwd": self.password})
		self.assertEqual(response.status_code, 200)
		return client

	def member(self) -> str:
		return frappe.db.get_value(DOCTYPE, RECORD, "user")

	def test_anonymize_ended_memberships_guest_denied(self):
		response = self.send(get_test_client(use_cookies=False), API, {})

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.member(), MEMBER)

	def test_anonymize_ended_memberships_foreign_data_denied(self):
		response = self.send(self.login(PLAIN), API, {})

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.member(), MEMBER)

	def test_a_system_manager_may_run_the_cleanup(self):
		response = self.send(self.login(MANAGER), API, {})

		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:500])
		self.assertNotEqual(self.member(), MEMBER)
