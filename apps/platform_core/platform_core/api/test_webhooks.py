# SPDX-License-Identifier: MIT
"""Authorization tests of the event subscription endpoints (CC-P241, G-3).

The tests reuse the stand-ins of `platform_core.tests.test_cc_p241`. Two sites have their own
store and queue. The open site decides which store the endpoints reach, as the Frappe site
context does. A guest is refused before any record is read. A site administrator never reaches
the subscriptions or the stored notifications of another site.
"""

from platform_core.sdk import webhooks
from platform_core.tests import test_cc_p241 as cc

GUEST = "Guest"
SITE_A = "cc-p241-a.localhost"
SITE_B = "cc-p241-b.localhost"


class WebhookEndpointAccessTest(cc.WebhookCase):
	def setUp(self):
		super().setUp()
		self.frappe.local.site = SITE_A
		self.stores = {SITE_A: self.store, SITE_B: cc.MemoryStore()}
		self.queues = {SITE_A: self.queue, SITE_B: cc.RecordedQueue()}
		# Site B already has one subscription and one stored notification.
		self.b_subscription = self.stores[SITE_B].add_subscription(
			"order.created",
			"CC-P241 Site B Co",
			"https://hooks-b.cc-p241.example.invalid/events",
			"whsec_AAAA",
		)
		self.b_undelivered = self.stores[SITE_B].add_undelivered(
			{
				"subscription": self.b_subscription,
				"event": "order.created",
				"company": "CC-P241 Site B Co",
				"delivery_id": "00000000-0000-4000-8000-0000000241b0",
				"body": '{"order":"CCP241-SITE-B"}',
				"attempts": 3,
				"last_status": 500,
				"status": webhooks.PENDING,
			}
		)

	def service(self):
		site = self.frappe.local.site
		return webhooks.EventDelivery(
			self.stores[site], queue=self.queues[site], request=self.receiver, clock=self.clock
		)

	def as_guest(self):
		self.frappe.session.user = GUEST
		self.frappe._roles = ["Guest"]

	def assert_site_b_unchanged(self):
		self.assertEqual(list(self.stores[SITE_B].subscriptions), [self.b_subscription])
		self.assertEqual(self.stores[SITE_B].undelivered[self.b_undelivered]["status"], webhooks.PENDING)
		self.assertEqual(self.queues[SITE_B].jobs, [])
		self.assertEqual(self.receiver.received, [])

	def test_create_event_subscription_guest_denied(self):
		self.as_guest()
		with self.assertRaises(self.frappe.PermissionError):
			self.subscribe()
		self.assertEqual(self.store.subscriptions, {})
		self.assert_site_b_unchanged()

	def test_create_event_subscription_foreign_data_denied(self):
		"""Site A's administrator adds a receiver only to site A. Site B's events never reach it."""
		created = self.subscribe(url="https://hooks-a.cc-p241.example.invalid/events")
		self.assertEqual(list(self.store.subscriptions), [created["name"]])
		self.assert_site_b_unchanged()

		self.frappe.local.site = SITE_B
		self.assertEqual(len(webhooks.publish_event("order.created", self.company, b"{}")), 0)
		self.assertEqual(self.queues[SITE_B].jobs, [])

	def test_redeliver_undelivered_event_guest_denied(self):
		self.as_guest()
		with self.assertRaises(self.frappe.PermissionError):
			self.api.redeliver_undelivered_event(name=self.b_undelivered)
		self.assertEqual(self.queue.jobs, [])
		self.assert_site_b_unchanged()

	def test_redeliver_undelivered_event_foreign_data_denied(self):
		"""Site A's administrator cannot redeliver a notification that site B stored."""
		with self.assertRaises(self.frappe.DoesNotExistError):
			self.api.redeliver_undelivered_event(name=self.b_undelivered)
		self.assertEqual(self.queue.jobs, [])
		self.assert_site_b_unchanged()
