"""Guest and foreign data tests of the reseller endpoints (G-169, G-170, AJA-899).

Written before any code change (D-2). The security audit of `dev/security/endpoints.py`
asks two named tests for each endpoint of `platform_core.api.reseller`. These tests send real
requests through the WSGI application of Frappe (D-6) and run with `dev/bin/test platform_core`.

A tenant is its own Frappe site. The other reseller is the made-up tenant `OTHER_RESELLER`.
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
REQUEST = "PLT Reseller Customer Request"
API = "/api/method/platform_core.api.reseller."
FAKE_LOGIN_TEXT = "Sahte-Parola-898-bayi!"
RESELLER = "pr.bayi.898@example.test"
OTHER_RESELLER = "baska-bayi-898.example.test"
OWN_CUSTOMER = "kendi-musteri-898.example.test"
OTHER_CUSTOMER = "baska-musteri-898.example.test"
NEW_REQUEST = {"customer_name": "Örnek Müşteri 898", "contact_email": "ornek.898@example.test"}


@unittest.skipIf(frappe is None, "Frappe is not installed: the HTTP tests run with dev/bin/test")
class TestResellerEndpointSecurity(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.site = frappe.local.site
		cls.clean()
		doc = frappe.get_doc(
			doctype="User",
			email=RESELLER,
			first_name="pr.bayi.898",
			send_welcome_email=0,
			role_profiles=[{"role_profile": "Reseller Admin"}],
		)
		doc.insert(ignore_permissions=True)
		update_password(RESELLER, FAKE_LOGIN_TEXT)
		for reseller, customer in ((cls.site, OWN_CUSTOMER), (OTHER_RESELLER, OTHER_CUSTOMER)):
			frappe.get_doc(
				doctype=LINK,
				reseller_tenant=reseller,
				customer_tenant=customer,
				customer_name=customer,
				site_status="Active",
			).insert(ignore_permissions=True)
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
		for doctype in (LINK, REQUEST):
			if frappe.db.exists("DocType", doctype):
				frappe.db.delete(doctype)
		if frappe.db.exists("User", RESELLER):
			frappe.delete_doc("User", RESELLER, force=True, ignore_permissions=True)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		super().tearDown()

	def send(self, client, method: str, path: str, body=None, query=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": path, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		if query:
			kwargs["query_string"] = query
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
		response = self.send(client, "POST", "/api/method/login", body={"usr": RESELLER, "pwd": FAKE_LOGIN_TEXT})
		self.assertEqual(response.status_code, 200, response.data[:300])
		return client

	def foreign_request(self) -> str:
		doc = frappe.get_doc(
			doctype=REQUEST,
			reseller_tenant=OTHER_RESELLER,
			customer_name="Başka Bayi Müşterisi 898",
			contact_email="baska.musteri.898@example.test",
		).insert(ignore_permissions=True)
		return doc.name

	def assert_denied(self, response):
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertNotIn(OWN_CUSTOMER.encode(), response.data)
		self.assertNotIn(OTHER_CUSTOMER.encode(), response.data)

	def test_list_customers_guest_denied(self):
		self.assert_denied(self.send(self.guest(), "GET", API + "list_customers"))

	def test_list_customers_foreign_data_denied(self):
		response = self.send(self.login(), "GET", API + "list_customers")

		self.assertEqual(response.status_code, 200, response.data[:300])
		listed = [row["customer_tenant"] for row in response.json["message"]]
		self.assertEqual(listed, [OWN_CUSTOMER])
		self.assertNotIn(OTHER_CUSTOMER.encode(), response.data)

	def test_customer_status_guest_denied(self):
		response = self.send(
			self.guest(), "GET", API + "customer_status", query={"customer_tenant": OWN_CUSTOMER}
		)
		self.assert_denied(response)

	def test_customer_status_foreign_data_denied(self):
		response = self.send(
			self.login(), "GET", API + "customer_status", query={"customer_tenant": OTHER_CUSTOMER}
		)
		self.assert_denied(response)

	def test_request_customer_guest_denied(self):
		before = frappe.db.count(REQUEST)

		self.assert_denied(self.send(self.guest(), "POST", API + "request_customer", NEW_REQUEST))

		self.assertEqual(frappe.db.count(REQUEST), before)

	def test_request_customer_foreign_data_denied(self):
		# The reseller names the other reseller. The endpoint must use the serving site only.
		body = {**NEW_REQUEST, "reseller_tenant": OTHER_RESELLER, "customer_tenant": OTHER_CUSTOMER}
		foreign_before = frappe.db.count(REQUEST, {"reseller_tenant": OTHER_RESELLER})

		response = self.send(self.login(), "POST", API + "request_customer", body)

		self.assertEqual(response.status_code, 200, response.data[:300])
		name = response.json["message"]["name"]
		self.assertEqual(frappe.db.get_value(REQUEST, name, "reseller_tenant"), self.site)
		self.assertEqual(frappe.db.count(REQUEST, {"reseller_tenant": OTHER_RESELLER}), foreign_before)

	def test_approve_customer_request_guest_denied(self):
		name = self.foreign_request()

		response = self.send(self.guest(), "POST", API + "approve_customer_request", {"request": name})

		self.assert_denied(response)
		self.assertEqual(frappe.db.get_value(REQUEST, name, "status"), "Pending")

	def test_approve_customer_request_foreign_data_denied(self):
		name = self.foreign_request()

		response = self.send(self.login(), "POST", API + "approve_customer_request", {"request": name})

		self.assert_denied(response)
		self.assertEqual(frappe.db.get_value(REQUEST, name, "status"), "Pending")

	def test_list_commissions_guest_denied(self):
		self.assert_denied(self.send(self.guest(), "GET", API + "list_commissions"))

	def test_list_commissions_foreign_data_denied(self):
		entry_doctype = "PLT Reseller Commission Entry"
		frappe.db.delete(entry_doctype)
		for row_name, reseller, customer, invoice_no in (
			("own-comm-898", self.site, OWN_CUSTOMER, "INV-OWN-898"),
			("other-comm-898", OTHER_RESELLER, OTHER_CUSTOMER, "INV-OTHER-898"),
		):
			frappe.get_doc(
				{
					"doctype": entry_doctype,
					"name": row_name,
					"entry_key": f"earned:{invoice_no}",
					"reseller_tenant": reseller,
					"customer_tenant": customer,
					"invoice_number": invoice_no,
					"entry_type": "Earned",
					"currency": "TRY",
					"net_amount": "1000.00",
					"commission_rate": "20.00",
					"commission_amount": "200.00",
					"occurred_on": "2026-12-26",
				}
			).db_insert()
		try:
			response = self.send(
				self.login(),
				"GET",
				API + "list_commissions",
				query={"reseller_tenant": OTHER_RESELLER},
			)
			self.assertEqual(response.status_code, 200, response.data[:300])
			listed = [row["customer_tenant"] for row in response.json["message"]]
			self.assertEqual(listed, [OWN_CUSTOMER])
			self.assertNotIn(OTHER_CUSTOMER.encode(), response.data)
		finally:
			frappe.db.delete(entry_doctype)
			# Committed on purpose: self.send committed the two test rows above.
			frappe.db.commit()  # nosemgrep: frappe-request-commit

	def test_set_commission_rate_guest_denied(self):
		response = self.send(
			self.guest(),
			"POST",
			API + "set_commission_rate",
			{"commission_rate": "25.00", "effective_from": "2026-12-27"},
		)
		self.assert_denied(response)

	def test_set_commission_rate_foreign_data_denied(self):
		rate_doctype = "PLT Reseller Commission Rate"
		before = frappe.db.count(rate_doctype)
		response = self.send(
			self.login(),
			"POST",
			API + "set_commission_rate",
			{"commission_rate": "25.00", "effective_from": "2026-12-27"},
		)
		self.assert_denied(response)
		self.assertEqual(frappe.db.count(rate_doctype), before)

	def test_record_paid_invoice_guest_denied(self):
		response = self.send(
			self.guest(),
			"POST",
			API + "record_paid_invoice",
			{"customer_tenant": OWN_CUSTOMER, "invoice_number": "INV-GUEST-898", "net_amount": "1000.00"},
		)
		self.assert_denied(response)

	def test_record_paid_invoice_foreign_data_denied(self):
		entry_doctype = "PLT Reseller Commission Entry"
		before = frappe.db.count(entry_doctype)
		response = self.send(
			self.login(),
			"POST",
			API + "record_paid_invoice",
			{"customer_tenant": OTHER_CUSTOMER, "invoice_number": "INV-FOR-898", "net_amount": "1000.00"},
		)
		self.assert_denied(response)
		self.assertEqual(frappe.db.count(entry_doctype), before)

	def test_record_invoice_refund_guest_denied(self):
		response = self.send(
			self.guest(),
			"POST",
			API + "record_invoice_refund",
			{"invoice_number": "INV-OTHER-898"},
		)
		self.assert_denied(response)

	def test_record_invoice_refund_foreign_data_denied(self):
		entry_doctype = "PLT Reseller Commission Entry"
		before = frappe.db.count(entry_doctype)
		response = self.send(
			self.login(),
			"POST",
			API + "record_invoice_refund",
			{"invoice_number": "INV-OTHER-898"},
		)
		self.assert_denied(response)
		self.assertEqual(frappe.db.count(entry_doctype), before)
