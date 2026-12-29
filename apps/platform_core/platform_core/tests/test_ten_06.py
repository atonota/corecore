# SPDX-License-Identifier: MIT
"""TEN-06: event delivery keeps companies and sites apart.

Expected behaviour comes from task TEN-06 and `contracts/platform_core-webhooks.openapi.yaml`:

- TEN-06-A: a subscriber of one company or one site never gets the notification of another one.
  A tenant administrator may add a receiver only for a company that Frappe gives the user.
- TEN-06-B: the allowed action of the same company succeeds. Its receiver gets one signed delivery.

The tests call the HTTP endpoint `platform_core.api.webhooks.create_event_subscription` and the
published entry point `platform_core.sdk.webhooks.publish_event`, as a client and a module do.
The company of a user comes from the Frappe "Company" user permissions and the user default,
read through `platform_core.access.panel_reports.user_companies`. Frappe is the local stand-in of
`platform_core.tests.test_cc_p241`.
Every company, user, site and address is fictional. No request leaves the machine.
"""

import base64
import hashlib
import hmac

from platform_core.sdk import webhooks
from platform_core.tests import test_cc_p241 as cc

COMPANY_A = "TEN-06 Alpha Co"
COMPANY_B = "TEN-06 Beta Co"
ADMIN_A = "admin-a@ten-06.example.invalid"
ADMIN_B = "admin-b@ten-06.example.invalid"
CLERK_A = "clerk-a@ten-06.example.invalid"
SITE_A = "ten-06-a.localhost"
SITE_B = "ten-06-b.localhost"
RECEIVER_A = "https://hooks-a.ten-06.example.invalid/events"
RECEIVER_B = "https://hooks-b.ten-06.example.invalid/events"
EVENT = "invoice.issued"


class CompanyIsolationCase(cc.WebhookCase):
	"""Two companies share site A. Site B has its own store and queue."""

	company = COMPANY_A

	def setUp(self):
		super().setUp()
		# The "Company" user permissions of the fictional users. The clerk has no admin role.
		self.frappe.company_permissions = {ADMIN_A: [COMPANY_A], ADMIN_B: [COMPANY_B], CLERK_A: [COMPANY_A]}
		self.frappe.local.site = SITE_A
		self.stores = {SITE_A: self.store, SITE_B: cc.MemoryStore()}
		self.queues = {SITE_A: self.queue, SITE_B: cc.RecordedQueue()}

	def service(self):
		site = self.frappe.local.site
		return webhooks.EventDelivery(
			self.stores[site], queue=self.queues[site], request=self.receiver, clock=self.clock
		)

	def act_as(self, user, *roles, site=SITE_A):
		self.frappe.session.user = user
		self.frappe._roles = list(roles)
		self.frappe.local.site = site

	def add_receiver(self, company, url):
		return self.api.create_event_subscription(event=EVENT, company=company, url=url)

	def signature_is_valid(self, request, secret):
		headers = request["headers"]
		signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + request["body"]
		digest = hmac.digest(webhooks.secret_key(secret), signed, hashlib.sha256)
		return hmac.compare_digest(headers["webhook-signature"], "v1," + base64.b64encode(digest).decode())


class TestSubscriberNeverGetsAnotherTenantsNotification(CompanyIsolationCase):
	"""TEN-06-A."""

	def test_admin_of_one_company_cannot_subscribe_to_another_company(self):
		self.act_as(ADMIN_B, "Tenant Admin")
		self.add_receiver(COMPANY_B, RECEIVER_B)

		self.act_as(ADMIN_A, "Tenant Admin")
		with self.assertRaises(self.frappe.PermissionError):
			self.add_receiver(COMPANY_B, RECEIVER_A)

		# Company B's event reaches only company B's own receiver, never the one of company A.
		webhooks.publish_event(EVENT, COMPANY_B, b'{"invoice":"TEN06-B-0001"}')
		self.queue.run_all()
		self.assertEqual([request["url"] for request in self.receiver.received], [RECEIVER_B])
		self.assertEqual({row["company"] for row in self.store.subscriptions.values()}, {COMPANY_B})

	def test_unauthorized_role_and_unknown_user_are_refused(self):
		self.act_as(CLERK_A, "Employee")
		with self.assertRaises(self.frappe.PermissionError):
			self.add_receiver(COMPANY_A, RECEIVER_A)

		# A tenant administrator without any company gets no company's events.
		self.act_as("nobody@ten-06.example.invalid", "Tenant Admin")
		with self.assertRaises(self.frappe.PermissionError):
			self.add_receiver(COMPANY_A, RECEIVER_A)
		self.assertEqual((self.store.subscriptions, self.queue.jobs), ({}, []))

	def test_subscriber_of_one_site_never_gets_the_other_sites_notification(self):
		self.act_as(ADMIN_A, "Tenant Admin")
		self.add_receiver(COMPANY_A, RECEIVER_A)

		# Site B publishes an event with the same company name. Site A's receiver gets nothing.
		self.act_as(ADMIN_A, "Tenant Admin", site=SITE_B)
		self.assertEqual(webhooks.publish_event(EVENT, COMPANY_A, b'{"invoice":"TEN06-SB-1"}'), [])
		self.assertEqual((self.queues[SITE_B].jobs, self.queue.jobs), ([], []))
		self.assertEqual(self.receiver.received, [])


class TestSameCompanyAllowedActionSucceeds(CompanyIsolationCase):
	"""TEN-06-B."""

	def test_company_admin_subscribes_and_gets_the_signed_notification(self):
		self.act_as(ADMIN_A, "Tenant Admin")
		created = self.add_receiver(COMPANY_A, RECEIVER_A)
		self.assertEqual((created["company"], created["url"]), (COMPANY_A, RECEIVER_A))

		body = b'{"invoice":"TEN06-A-0001","total":"42.00"}'
		delivery_ids = webhooks.publish_event(EVENT, COMPANY_A, body)
		self.assertEqual(self.queue.run_all(), 1)

		[request] = self.receiver.received
		self.assertEqual((request["url"], request["body"]), (RECEIVER_A, body))
		self.assertEqual(request["headers"]["webhook-id"], delivery_ids[0])
		self.assertTrue(self.signature_is_valid(request, created["secret"]))

	def test_user_default_company_is_allowed(self):
		self.frappe.company_permissions.pop(ADMIN_A)
		self.frappe.default_companies[ADMIN_A] = COMPANY_A
		self.act_as(ADMIN_A, "Tenant Admin")
		self.assertEqual(self.add_receiver(COMPANY_A, RECEIVER_A)["company"], COMPANY_A)

	def test_site_administrator_may_subscribe_for_any_company(self):
		self.act_as("Administrator", "Administrator")
		self.assertEqual(self.add_receiver(COMPANY_B, RECEIVER_B)["company"], COMPANY_B)
