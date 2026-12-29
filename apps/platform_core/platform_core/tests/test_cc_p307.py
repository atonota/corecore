# SPDX-License-Identifier: MIT
"""Commercial mail on an isolated site with a fake registry."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from platform_core import notification_email as mail

USER = "consent@example.test"


class TestCommercialConsent(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("commercial_consent")
		self.addCleanup(frappe.db.rollback, save_point="commercial_consent")
		self.addCleanup(frappe.cache.hdel, "fake_iys:Email", USER)
		self.enterContext(patch.dict(frappe.conf, iys_provider="fake"))
		self.send = self.enterContext(patch.object(frappe, "sendmail"))
		self.enterContext(patch.object(mail.ChannelPreferences, "allowed_channels", return_value=("email",)))
		self.payload = dict(
			recipient=USER, event_key="offer", notification={"subject": "Offer", "message": "Text"}, args={}
		)

	def test_missing_consent_blocks_delivery_and_queue(self):
		for action in (mail.deliver_notification, mail.enqueue_notification):
			delivery = action(**self.payload, event_type="commercial")
			self.assertEqual(delivery.reason_code, "IYS_CONSENT_REQUIRED")
			self.assertFalse(delivery.delivered_channels)
		self.send.assert_not_called()

	def test_invoice_bypasses_registry(self):
		frappe.conf.iys_provider = None
		self.assertTrue(mail.send_notification(**self.payload, event_type="invoice"))
		self.send.assert_called_once()

	def consent(self):
		return frappe.get_doc(
			{
				"doctype": "PLT Commercial Consent",
				"recipient": USER,
				"channel": "Email",
				"status": "Approved",
				"source": "Confirmation link",
				"confirmed_at": frappe.utils.now_datetime(),
			}
		).insert()

	def test_remote_rejection_stops_mail_before_manual_sync(self):
		from platform_core.commercial_consent import provider, sync_commercial_consents

		doc = self.consent()
		self.assertTrue(mail.send_notification(**self.payload, event_type="commercial"))
		provider().report(USER, "Email", "Rejected", None)
		self.assertFalse(mail.send_notification(**self.payload, event_type="commercial"))
		self.assertEqual(sync_commercial_consents(), 1)
		self.assertEqual(doc.reload().status, "Rejected")
		self.assertEqual(sync_commercial_consents(), 0)
		self.send.assert_called_once()

	def test_local_rejection_reaches_registry(self):
		from platform_core.commercial_consent import provider

		doc = self.consent()
		doc.status = "Rejected"
		doc.save()
		self.assertEqual(provider().decision(USER, "Email").status, "Rejected")

	def test_reapproval_requires_new_evidence(self):
		from platform_core.commercial_consent import provider, sync_commercial_consents

		doc = self.consent()
		doc.status = "Rejected"
		doc.save()
		provider().report(USER, "Email", "Approved", None)
		self.assertEqual(sync_commercial_consents(), 0)
		self.assertFalse(mail.send_notification(**self.payload, event_type="commercial"))
		provider().report(USER, "Email", "Approved", frappe.utils.now_datetime())
		self.assertEqual(sync_commercial_consents(), 1)
		self.assertTrue(mail.send_notification(**self.payload, event_type="commercial"))

	def test_provider_failure_blocks_approved_recipient(self):
		self.consent()
		frappe.conf.iys_provider = None
		self.assertFalse(mail.send_notification(**self.payload, event_type="commercial"))
		self.send.assert_not_called()

	def test_guest_cannot_pull_decisions(self):
		from platform_core.commercial_consent import sync_commercial_consents

		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			sync_commercial_consents()

	def test_sync_reads_decisions_after_first_page(self):
		from platform_core.commercial_consent import provider, sync_commercial_consents

		registry = provider()
		for index in range(101):
			recipient = f"page-{index}@example.test"
			self.addCleanup(frappe.cache.hdel, "fake_iys:Email", recipient)
			frappe.get_doc(
				{
					"doctype": "PLT Commercial Consent",
					"recipient": recipient,
					"channel": "Email",
					"status": "Rejected",
					"source": "Test",
				}
			).insert()
			registry.report(recipient, "Email", "Approved", frappe.utils.now_datetime())
		self.assertEqual(sync_commercial_consents(), 101)
		self.assertEqual(sync_commercial_consents(), 0)
