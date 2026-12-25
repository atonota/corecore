# SPDX-License-Identifier: MIT
"""Server-side paging of `list_customers` (G-150, AJA-6867).

Written before the code (D-2). The tests send real requests through the WSGI application of
Frappe (D-6) and run with `dev/bin/test platform_core --module platform_core.api.test_reseller_paging`.
All people and tenants are made up. Every address ends with `@example.test`.
"""

from __future__ import annotations

import json
import unittest

try:
	import frappe
	from frappe.tests import IntegrationTestCase
	from frappe.tests.test_api import make_request
	from frappe.utils import get_test_client
	from frappe.utils.password import update_password
except ImportError:
	frappe = None
	IntegrationTestCase = unittest.TestCase

LINK = "PLT Reseller Customer Link"
API = "/api/method/platform_core.api.reseller.list_customers"
FAKE_LOGIN_TEXT = "Sahte-Parola-6867-bayi!"
RESELLER = "pr.bayi.6867@example.test"
OTHER_RESELLER = "baska-bayi-6867.example.test"
OWN = ("a-musteri-6867.example.test", "b-musteri-6867.example.test", "c-musteri-6867.example.test")
OTHER_CUSTOMER = "b2-baska-musteri-6867.example.test"
INDEX = "reseller_tenant_customer_tenant_index"


@unittest.skipIf(frappe is None, "Frappe is not installed: the HTTP tests run with dev/bin/test")
class TestResellerCustomerPaging(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.site = frappe.local.site
		cls.clean()
		frappe.get_doc(
			doctype="User",
			email=RESELLER,
			first_name="pr.bayi.6867",
			send_welcome_email=0,
			role_profiles=[{"role_profile": "Reseller Admin"}],
		).insert()
		update_password(RESELLER, FAKE_LOGIN_TEXT)
		rows = [(cls.site, customer) for customer in OWN] + [(OTHER_RESELLER, OTHER_CUSTOMER)]
		for reseller, customer in rows:
			frappe.get_doc(
				doctype=LINK,
				reseller_tenant=reseller,
				customer_tenant=customer,
				customer_name=customer,
				site_status="Active",
			).insert()
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		cls.clean()
		# Committed on purpose: other connections must see this.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		super().tearDownClass()

	@classmethod
	def clean(cls):
		frappe.db.delete(LINK, {"customer_tenant": ("in", [*OWN, OTHER_CUSTOMER])})
		if frappe.db.exists("User", RESELLER):
			frappe.delete_doc("User", RESELLER, force=True)

	def get(self, query=None):
		client = get_test_client(use_cookies=True)
		login = {
			"base_url": f"http://{self.site}",
			"path": "/api/method/login",
			"method": "POST",
			"headers": {"Content-Type": "application/json"},
		}
		login["data"] = json.dumps({"usr": RESELLER, "pwd": FAKE_LOGIN_TEXT})
		self.assertEqual(make_request(client.open, args=(), kwargs=login, site=self.site).status_code, 200)
		kwargs = {
			"base_url": f"http://{self.site}",
			"path": API,
			"method": "GET",
			"headers": {"Accept": "application/json"},
		}
		if query:
			kwargs["query_string"] = query
		return make_request(client.open, args=(), kwargs=kwargs, site=self.site)

	def tenants(self, response) -> list[str]:
		self.assertEqual(response.status_code, 200, response.data[:300])
		return [row["customer_tenant"] for row in response.json["message"]]

	def test_without_parameters_the_whole_short_list_comes_back(self):
		self.assertEqual(self.tenants(self.get()), list(OWN))

	def test_a_page_comes_from_the_server_in_order(self):
		self.assertEqual(self.tenants(self.get({"start": 1, "page_length": 1})), [OWN[1]])
		self.assertEqual(self.tenants(self.get({"start": 2, "page_length": 2})), [OWN[2]])
		self.assertEqual(self.tenants(self.get({"start": 3, "page_length": 2})), [])

	def test_a_row_carries_only_the_listed_fields(self):
		rows = self.get({"page_length": 1}).json["message"]
		self.assertEqual(set(rows[0]), {"customer_tenant", "customer_name", "status"})

	def test_a_page_never_shows_another_resellers_customer(self):
		listed = []
		for start in range(4):
			listed += self.tenants(self.get({"start": start, "page_length": 1}))
		self.assertEqual(listed, list(OWN))

	def test_fractional_offset_cannot_be_truncated(self):
		from platform_core.reseller.customers import InvalidInput, _whole

		with self.assertRaises(InvalidInput):
			_whole(1.2, "start", 0, 2147483647)

	def test_a_wrong_page_is_refused_with_400(self):
		for query in (
			{"page_length": 0},
			{"page_length": 101},
			{"page_length": "on"},
			{"start": -1},
			{"start": "x"},
			{"start": "2147483648"},
			{"start": "1.2"},
			{"start": "+1"},
			{"page_length": "1_0"},
			{"start": " 1 "},
		):
			with self.subTest(query=query):
				response = self.get(query)
				self.assertEqual(response.status_code, 400, response.data[:300])
				self.assertNotIn(OWN[0].encode(), response.data)

	def test_the_link_table_has_the_index_of_the_list_query(self):
		rows = frappe.db.sql("SHOW INDEX FROM `tabPLT Reseller Customer Link` WHERE Key_name = %s", INDEX, as_dict=True)
		columns = [row.Column_name for row in sorted(rows, key=lambda row: row.Seq_in_index)]
		self.assertEqual(columns, ["reseller_tenant", "customer_tenant"])
