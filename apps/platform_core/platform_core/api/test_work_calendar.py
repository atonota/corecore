# SPDX-License-Identifier: MIT
"""CC-P261 work calendar import over the Frappe request path.

A guest gets 403. A signed-in user without the create and write permissions on
"PLT Work Calendar" gets 403. Neither request asks the holiday source or writes a record.
A permitted user on a site without a holiday source gets 417 and no record.
The expected results come from task CC-P261 and `contracts/platform_core-work-calendar.openapi.yaml`.
"""

import json
import secrets

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

API = "/api/method/platform_core.api.work_calendar.import_work_calendar"
DOCTYPE = "PLT Work Calendar"
COUNTRY = "CC P261 Sample Country"
MANAGER = "work-calendar-manager@example.test"
OTHER = "work-calendar-other@example.test"


class TestWorkCalendarEndpoint(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		if not frappe.db.exists("Country", COUNTRY):
			frappe.get_doc({"doctype": "Country", "country_name": COUNTRY, "code": "zz"}).insert()
		for email, roles in ((MANAGER, [{"role": "System Manager"}]), (OTHER, [])):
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
		frappe.db.delete(DOCTYPE, {"country": COUNTRY})
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE, {"country": COUNTRY})
		for email in (MANAGER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	def call(self, client):
		kwargs = {
			"path": API,
			"method": "POST",
			"headers": {"Accept": "application/json", "Content-Type": "application/json"},
			"data": json.dumps({"country": COUNTRY, "year": 2027}),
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
		return frappe.db.count(DOCTYPE, {"country": COUNTRY})

	# --- security gate pairs ---

	def test_import_work_calendar_guest_denied(self):
		response = self.call(get_test_client(use_cookies=False))

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.record_count(), 0)

	def test_import_work_calendar_foreign_data_denied(self):
		"""A user without permission on the calendar records cannot write the site's calendar."""
		response = self.call(self.login(OTHER))

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.record_count(), 0)

	# --- behaviour ---

	def test_site_without_holiday_source_writes_nothing(self):
		response = self.call(self.login(MANAGER))

		self.assertEqual(response.status_code, 417)
		self.assertEqual(self.record_count(), 0)
