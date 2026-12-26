# SPDX-License-Identifier: MIT
"""HTTP access checks for the data region audit endpoint (CC-P270).

A guest never reaches the endpoint. A signed-in user without the `System Manager` role gets 403 and
no list of targets. The endpoint only reads.
"""

import frappe
from frappe.installer import update_site_config
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

ENDPOINT = "/api/method/platform_core.data_region.region_mismatches"


class TestRegionMismatchesAccess(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		update_site_config("data_region", "tr")
		update_site_config("ai_data_regions", ["eu"])
		self.addCleanup(update_site_config, "data_region", "None")
		self.addCleanup(update_site_config, "ai_data_regions", "None")

	def request(self, headers):
		return make_request(
			target=get_test_client().get,
			args=(ENDPOINT,),
			kwargs={"base_url": f"http://{frappe.local.site}", "headers": headers},
		)

	def assert_denied(self, response):
		self.assertEqual(response.status_code, 403, response.get_data(as_text=True)[:300])
		self.assertEqual(response.json.get("exc_type"), "PermissionError")
		self.assertNotIn("mismatches", response.get_data(as_text=True))

	def test_region_mismatches_guest_denied(self):
		self.assert_denied(self.request({}))

	def test_region_mismatches_foreign_data_denied(self):
		email = f"ccp270-plain-{frappe.generate_hash(length=8)}@example.test"
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "CCP270", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		user.api_key = frappe.generate_hash(length=15)
		user.api_secret = frappe.generate_hash(length=15)
		user.save(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(frappe.db.commit)
		self.addCleanup(frappe.delete_doc, "User", email, ignore_permissions=True, force=True)
		token = f"token {user.api_key}:{user.get_password('api_secret')}"

		self.assert_denied(self.request({"Authorization": token}))
