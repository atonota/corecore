# SPDX-License-Identifier: MIT
"""CC-P430: one call sends a notification by email, SMS and push (criteria A, B and C of the task).

`NotificationDispatcher.deliver` runs with the product email, web push and SMS channels. The trial
site `cc-p430.test` keeps its records in memory and has no in-app channel. Every provider is fake.
"""

import dataclasses
import datetime
import html
import importlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.tests.test_cc_p433 import RULES, MemoryDeliveryStore, deliveries, retention_rules

notification_email = importlib.import_module("platform_core.notification_email")
notification_sms = importlib.import_module("platform_core.notification_sms")
web_push = importlib.import_module("platform_core.web_push")

USER = "ayse.demir@cc-p430.test"
SMS_TEMPLATE = {"key": "cc_p430_order", "message": "Order {number} is ready", "max_segments": 1}
NOTICE = {"subject": "Order {number} is ready", "message": "Order {number} is ready.", "sms": SMS_TEMPLATE}
COUNTRIES = {"TR": {"sender_name": "CCP430", "template_registrations": {"cc_p430_order": "TR-430"}}}
SITE_CONFIG = {"sms_provider": "fake", "sms_country_settings": COUNTRIES}
SENT = ("Sent", None)


class TrialDatabase:
	"""The users, user defaults, Email Queue and browser push subscription of the trial site."""

	def __init__(self):
		self.users = {USER: {"enabled": 1, "mobile_no": "+905550000043"}}
		self.user_defaults: dict[tuple[str, str], str] = {}
		self.email_queue: list[dict] = []
		self.subscription = web_push.StoredPushSubscription("sub-1", USER, "https://push.test/1", "k", "a")

	def get_value(self, doctype, name, field):
		return self.users.get(name, {}).get(field) if doctype == "User" else None

	def get_default(self, key, parent):
		return self.user_defaults.get((key, parent))

	def exists(self, doctype, filters):
		queued = [mail["message_id"] for mail in self.email_queue]
		return doctype == "Email Queue" and filters["message_id"] in queued

	def has_active(self, user):
		return user == USER

	def list_for_user(self, user):
		return [self.subscription] if user == USER else []

	def remember_delivery(self, _name, delivery_id):
		self.subscription = dataclasses.replace(self.subscription, last_delivery_id=delivery_id)


class TrialSite:
	def __init__(self):
		self.db, self.push, self.sms_outbox = TrialDatabase(), web_push.FakeWebPushProvider(), []
		self.store, self.sendmail = MemoryDeliveryStore(), lambda **mail: self.db.email_queue.append(mail)
		push = web_push.WebPushService(store=self.db, provider_factory=lambda: self.push)
		sms = notification_sms.SmsDispatcher(
			provider=notification_sms.sms_provider_from_settings(SITE_CONFIG, self.sms_outbox),
			site_config=SITE_CONFIG,
			locale_resolver=lambda _user: "en-GB",
			translate=lambda text, **_kwargs: text,
		)
		sms_channel = notification_sms.SmsNotificationChannel(sms, lambda _user: (self.mobile(), "TR"))
		policy = retention_rules.TenantRetentionPolicy(billing_country=lambda: "TR", rules=lambda: RULES)
		self.dispatcher = notification_email.NotificationDispatcher(
			preferences=notification_email.ChannelPreferences(
				self.db, None, push.is_enabled, notification_sms.sms_enabled(self.db, sms_channel)
			),
			queue_selector=SimpleNamespace(select=lambda _event: "default"),
			in_app_channel=None,
			email_channel=notification_email.FrappeEmailChannel(self.db, lambda **m: self.sendmail(**m)),
			web_push_channel=web_push.WebPushChannel(push),
			sms_channel=sms_channel,
			locale_resolver=lambda _user: "en-GB",
			translate=lambda text, **_kwargs: text,
			escape_html=html.escape,
			gender_neutral=lambda: False,
			delivery_log=deliveries.NotificationDeliveryLog(
				store=self.store, retention=policy, clock=lambda: datetime.datetime(2026, 12, 31, 9, 0)
			),
		)

	def mobile(self):
		return self.db.users[USER]["mobile_no"]

	def notify(self, **options):
		return self.dispatcher.deliver(
			recipient=USER, event_key="order:430", notification=NOTICE, args={"number": "430"}, **options
		)

	def sent(self):
		pushed = [push.title for _sub, push in self.push.deliveries]
		emails = [mail["subject"] for mail in self.db.email_queue]
		return emails, [sms.text for sms in self.sms_outbox], pushed

	def records(self):
		return {row["channel"]: (row["status"], row["reason_code"]) for row in self.store.rows.values()}


class TestCCP430OneCall(unittest.TestCase):
	def test_a_one_call_reaches_every_open_channel(self):
		site = TrialSite()
		outcome = site.notify()
		self.assertEqual(outcome.allowed_channels, ("in_app", "email", "web_push", "sms"))
		self.assertEqual(outcome.delivered_channels, ("email", "web_push", "sms"))
		self.assertEqual(site.sent(), (["Order 430 is ready"],) * 3)
		sms = site.sms_outbox[0]
		self.assertEqual((sms.phone, sms.template_registration_id), ("+905550000043", "TR-430"))
		self.assertEqual(site.records(), {"email": SENT, "sms": SENT, "web_push": SENT})

	def test_b_sms_turned_off_or_no_mobile_number_sends_email_but_no_sms(self):
		turned_off, no_mobile = TrialSite(), TrialSite()
		turned_off.db.user_defaults[(notification_sms.SMS_SETTING, USER)] = "0"
		no_mobile.db.users[USER]["mobile_no"] = ""
		for site in (turned_off, no_mobile):
			self.assertEqual(site.notify().allowed_channels, ("in_app", "email", "web_push"))
			self.assertEqual(site.sent()[:2], (["Order 430 is ready"], []))

	def test_c_the_same_event_twice_sends_one_message_per_channel(self):
		site = TrialSite()
		site.notify()
		self.assertEqual(site.notify().delivered_channels, ())
		self.assertEqual([len(messages) for messages in site.sent()], [1, 1, 1])
		self.assertEqual(len(site.store.rows), 3)

	def test_a_failing_channel_does_not_stop_the_others(self):
		site = TrialSite()
		site.sendmail = Mock(side_effect=ConnectionError("The trial mail server is down."))
		self.assertEqual(site.notify().delivered_channels, ("web_push", "sms"))
		failed = ("Unknown", "CHANNEL_NO_ANSWER")
		self.assertEqual(site.records(), {"email": failed, "sms": SENT, "web_push": SENT})

	def test_a_commercial_message_still_needs_consent(self):
		site = TrialSite()
		site.dispatcher._consent = SimpleNamespace(allows_email=lambda _user: False)
		with patch.object(notification_email.frappe, "logger", Mock(), create=True):
			outcome = site.notify(message_class="commercial")
		self.assertEqual(outcome.reason_code, "IYS_CONSENT_REQUIRED")
		self.assertEqual(site.sent(), ([], [], []))


if __name__ == "__main__":
	unittest.main()
