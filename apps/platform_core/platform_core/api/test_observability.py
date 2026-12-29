"""G-149 RUM collection point over the Frappe request path.

The beacon names no person and the answer carries no data. A beacon that names a person,
a tenant or a site is refused. The expected results come from requirement G-149 and
`contracts/platform_core-observability.openapi.yaml`.
"""

import json
import secrets
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

from platform_core.identity.tests import helpers as h
from platform_core.observability import response_time
from platform_core.tests.test_cc_p193 import OTHER_COMPANY, SIGNED_IN_USER, MetricsEndpointTestCase

ENDPOINT = "/api/method/platform_core.api.observability.collect_rum"
RESPONSE_TIMES_ENDPOINT = "/api/method/platform_core.api.observability.get_response_times"
STORE = "platform_core.observability.rum.store"
OWNER = "rum-owner@example.test"
OTHER = "rum-other@example.test"
COMPANY_ADMIN = "rum-company-admin@example.test"
OWNER_ROUTE = "/panel/owner-only-page/:name"
OTHER_ROUTE = "/panel/other-page"
# A beacon may not say who sent it or which tenant it belongs to.
FOREIGN_FIELDS = ("user", "owner", "email", "tenant", "site", "session_id")
STORED = {"message": {"stored": True}}


class TestRumCollectionPoint(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		for email, user_type in (
			(OWNER, "Website User"),
			(OTHER, "Website User"),
			(COMPANY_ADMIN, "System User"),
		):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
			account = frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"user_type": user_type,
					"send_welcome_email": 0,
					"new_password": cls.password,
				}
			).insert()
			if email == COMPANY_ADMIN:
				account.add_roles("System Manager")
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for email in (OWNER, OTHER, COMPANY_ADMIN):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		# The request runs in this process, so the patch collects every record the endpoint stores.
		patcher = mock.patch(STORE)
		self.store = patcher.start()
		self.addCleanup(patcher.stop)

	def beacon(self, route, **changes):
		beacon = {"route": route, "metrics": {"LCP": 1200, "CLS": 0.05}, "sample_rate": 1}
		beacon.update(changes)
		return beacon

	def send(self, client, body):
		kwargs = {
			"path": ENDPOINT,
			"method": "POST",
			"headers": {"Accept": "application/json", "Content-Type": "application/json"},
			"data": json.dumps(body),
		}
		return make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)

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
		self.assertNotIn("Server-Timing", response.headers)
		return client

	def anonymous(self):
		return get_test_client(use_cookies=False)

	def stored_records(self):
		return [call.args[0] for call in self.store.call_args_list]

	# --- security gate pair ---

	def test_collect_rum_guest_denied(self):
		"""A guest may send a beacon, but not one that names a person, a tenant or a site."""
		for field in FOREIGN_FIELDS:
			with self.subTest(field=field):
				response = self.send(self.anonymous(), self.beacon(OTHER_ROUTE, **{field: OWNER}))
				self.assertEqual(response.status_code, 417)
				self.assertNotIn("stored", response.json or {})
		# A record name in the route is refused too, so a guest cannot write someone's record into the log.
		response = self.send(self.anonymous(), self.beacon("/panel/user/" + OWNER))
		self.assertEqual(response.status_code, 417)
		self.assertEqual(self.stored_records(), [])

	def test_invalid_navigation_types_are_refused_without_storing(self):
		for navigation_type in ([], {}, 42):
			with self.subTest(navigation_type=navigation_type):
				response = self.send(self.anonymous(), self.beacon(OTHER_ROUTE, navigation_type=navigation_type))
				self.assertEqual(response.status_code, 417)
		self.store.assert_not_called()

	def test_collect_rum_foreign_data_denied(self):
		"""The answer never carries another person's beacon, and no beacon can name another person."""
		owner_record = self.beacon(OWNER_ROUTE, metrics={"LCP": 4321})
		self.assertEqual(self.send(self.login(OWNER), owner_record).json, STORED)

		other = self.login(OTHER)
		response = self.send(other, self.beacon(OTHER_ROUTE))

		# The other user gets the fixed answer only. Nothing of the owner's beacon comes back.
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json, STORED)
		self.assertRegex(response.headers.get("Server-Timing", ""), r"^app;dur=\d+\.\d$")
		body = response.get_data(as_text=True)
		for owner_value in (OWNER, "owner-only-page", "4321"):
			self.assertNotIn(owner_value, body)

		# A beacon that names the owner, another tenant or another site is refused and not stored.
		for field in FOREIGN_FIELDS:
			with self.subTest(field=field):
				response = self.send(other, self.beacon(OTHER_ROUTE, **{field: OWNER}))
				self.assertEqual(response.status_code, 417)
				self.assertNotIn("owner-only-page", response.get_data(as_text=True))

		# Only the two valid beacons were stored, and the server added no person to them.
		records = self.stored_records()
		self.assertEqual([record["route"] for record in records], [OWNER_ROUTE, OTHER_ROUTE])
		for record in records:
			self.assertEqual(set(record) - {"route", "metrics", "sample_rate", "navigation_type"}, set())
			line = json.dumps(record)
			self.assertNotIn(OWNER, line)
			self.assertNotIn(OTHER, line)

	# --- behaviour ---

	def test_guest_beacon_is_stored_without_a_person(self):
		response = self.send(self.anonymous(), self.beacon(OTHER_ROUTE, navigation_type="navigate"))
		self.assertEqual(response.status_code, 200)
		self.assertNotIn("Server-Timing", response.headers)
		self.assertEqual(response.json, STORED)
		self.assertEqual(
			self.stored_records(),
			[
				{
					"route": OTHER_ROUTE,
					"metrics": {"LCP": 1200, "CLS": 0.05},
					"sample_rate": 1.0,
					"navigation_type": "navigate",
				}
			],
		)

	def read_response_times(self, client, query_string=None):
		kwargs = {
			"path": RESPONSE_TIMES_ENDPOINT,
			"method": "GET",
			"headers": {"Accept": "application/json"},
		}
		if query_string is not None:
			kwargs["query_string"] = query_string
		return make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)

	def test_get_response_times_guest_denied(self):
		"""Guests cannot read company response-time measurements."""
		response = self.read_response_times(self.anonymous())
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("durations_ms", response.get_data(as_text=True))

	def test_get_response_times_foreign_data_denied(self):
		"""Only a company administrator reads the active company's summary; foreign selectors get 403."""
		active_company = response_time.FrappeObservabilityRuntime().current_company()
		response_time.default_tracker().clear(active_company)
		response_time.default_tracker().clear("foreign-company.example.test")
		self.addCleanup(response_time.default_tracker().clear, active_company)
		self.addCleanup(response_time.default_tracker().clear, "foreign-company.example.test")
		response_time.default_tracker().record_duration("foreign-company.example.test", 950.0)

		member_response = self.read_response_times(self.login(OTHER))
		self.assertEqual(member_response.status_code, 403)

		admin_client = self.login(COMPANY_ADMIN)
		for selector in ("company", "organization", "site", "tenant"):
			with self.subTest(selector=selector):
				denied = self.read_response_times(
					admin_client,
					query_string={selector: "foreign-company.example.test"},
				)
				self.assertEqual(denied.status_code, 403)

		own_response = self.read_response_times(admin_client)
		self.assertEqual(own_response.status_code, 200)
		summary = own_response.json["message"]
		self.assertEqual(summary["company"], active_company)
		self.assertNotIn(950.0, summary["durations_ms"])
		self.assertNotIn("foreign-company.example.test", own_response.get_data(as_text=True))

	def test_get_label_fallbacks_guest_denied(self):
		"""The public HTTP route must refuse anonymous scrapes."""
		response = self.read_label_fallbacks(self.anonymous())
		self.assertEqual(response.status_code, 403)

	def test_get_label_fallbacks_foreign_data_denied(self):
		"""A member gets no series. A company administrator can read Prometheus text."""
		response = self.read_label_fallbacks(self.login(OTHER))
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("platform_label_fallbacks_total", response.get_data(as_text=True))
		allowed = self.read_label_fallbacks(self.login(COMPANY_ADMIN))
		self.assertEqual(allowed.status_code, 200)
		self.assertIn("# TYPE platform_label_fallbacks_total counter", allowed.get_data(as_text=True))

	def read_label_fallbacks(self, client):
		return make_request(
			client.open,
			args=(),
			kwargs={"path": "/api/method/platform_core.api.observability.get_label_fallbacks", "method": "GET"},
			site=frappe.local.site,
		)


class TestMetricsEndpointSecurity(MetricsEndpointTestCase):
	"""CC-P193 security gate pair for the Prometheus metrics endpoint."""

	def test_get_metrics_guest_denied(self):
		"""A guest without the service token gets 403 and no metric."""
		response = self.scrape()
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertNotIn(b"platform_response_time_p95_seconds", response.data)

	def test_get_metrics_foreign_data_denied(self):
		"""Another service, a browser session and a company selector cannot read metrics."""
		other_service = self.scrape(self.metrics_token(azp="identity-sync"))
		self.assertEqual(other_service.status_code, 403, other_service.data[:300])
		browser = h.new_client()
		login = h.request(
			browser.post, "/api/method/login", json={"usr": SIGNED_IN_USER, "pwd": self.password}
		)
		self.assertEqual(login.status_code, 200, login.data[:300])
		self.assertEqual(self.scrape(client=browser).status_code, 403)
		for selector in ("company", "organization", "site", "tenant"):
			with self.subTest(selector=selector):
				denied = self.scrape(self.metrics_token(), **{selector: OTHER_COMPANY})
				self.assertEqual(denied.status_code, 417, denied.data[:300])
				self.assertNotIn(b"platform_response_time_p95_seconds", denied.data)
