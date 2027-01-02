# SPDX-License-Identifier: MIT
"""CC-P712: retry only the failed recipient of a notification email.

Expected behaviour comes from task CC-P712 and `contracts/platform_core-notification-deliveries.openapi.yaml`:
- CC-P712-A: of two recipients only the failed one is queued again, with a retry limit and backoff.
- CC-P712-B: the recipient who got the message gets no second message.

The emails go out through `NotificationDispatcher` and `FrappeEmailChannel`. The retry goes through
the endpoint `retry_failed_notification_emails`. The Email Queue and its worker are stand-ins. No
SMTP server is used. Each trial site `cc-p712-*.test` has its own stores. All people are fictional.
"""

import datetime
import html
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_cc_p433 import RULES, MemoryDeliveryStore, load_endpoints

notification_email = importlib.import_module("platform_core.notification_email")
deliveries = importlib.import_module("platform_core.notification_deliveries")
email_retry = importlib.import_module("platform_core.notification_email_retry")
retention_rules = importlib.import_module("platform_core.privacy.retention_rules")

SENT_AT = datetime.datetime(2027, 1, 2, 9, 0, 0)
EVENT = "invoice-ready:SINV-712"
NOTICE = {"subject": "Invoice {number} is ready", "message": "Invoice {number} is ready."}


class EventDeliveryStore(MemoryDeliveryStore):
	def for_event(self, event_key, channel):
		return [dict(row) for row in self.rows.values() if (row["event_key"], row["channel"]) == (event_key, channel)]


class TrialEmailQueue:
	"""Frappe's Email Queue with its worker. `failing` lists the addresses the server refuses."""

	def __init__(self):
		self.rows: dict[str, dict] = {}
		self.failing: set[str] = set()
		self.sent: list[str] = []
		self.reopened: list[str] = []

	def exists(self, doctype, filters):
		return doctype == "Email Queue" and filters["message_id"] in self.rows

	def sendmail(self, *, recipients, message_id, **_mail):
		self.rows[message_id] = {"name": f"queue-{len(self.rows) + 1}", "status": "Not Sent", "to": recipients[0]}

	def failed_queue(self, message_id):
		row = self.rows.get(message_id)
		return row["name"] if row and row["status"] == "Error" else None

	def reopen(self, name):
		row = next(row for row in self.rows.values() if row["name"] == name)
		self.reopened.append(name)
		row["status"] = "Not Sent"

	def flush(self):
		"""One worker run. A refused row ends in "Error", as after Frappe's own retry limit."""
		for row in self.rows.values():
			if row["status"] == "Not Sent":
				row["status"] = "Error" if row["to"] in self.failing else "Sent"
				if row["status"] == "Sent":
					self.sent.append(row["to"])


class TrialSite:
	def __init__(self, name):
		self.site = f"cc-p712-{name}.test"
		self.now = SENT_AT
		self.store = EventDeliveryStore()
		self.queue = TrialEmailQueue()
		policy = retention_rules.TenantRetentionPolicy(billing_country=lambda: "TR", rules=lambda: RULES)
		log = deliveries.NotificationDeliveryLog(store=self.store, retention=policy, clock=lambda: self.now)
		self.dispatcher = notification_email.NotificationDispatcher(
			preferences=SimpleNamespace(allowed_channels=lambda _recipient, _event: ("email",)),
			queue_selector=SimpleNamespace(select=lambda _event: "default"),
			in_app_channel=SimpleNamespace(deliver=lambda **_kwargs: True),
			email_channel=notification_email.FrappeEmailChannel(self.queue, self.queue.sendmail),
			locale_resolver=lambda _recipient: "en-GB",
			translate=lambda text, **_kwargs: text,
			escape_html=html.escape,
			gender_neutral=lambda: False,
			delivery_log=log,
		)
		self.good, self.bad = f"good.trial@{self.site}", f"bad.trial@{self.site}"

	def send_to_both(self):
		for recipient in (self.good, self.bad):
			self.dispatcher.deliver(recipient=recipient, event_key=EVENT, notification=NOTICE, args={"number": "712"})
		self.queue.failing.add(self.bad)
		self.queue.flush()

	def retry(self, *, allowed=True, event_key=EVENT):
		"""Call the endpoint as a user with or without the right to manage the Email Queue."""
		frappe_module = sys.modules["frappe"]
		with patch.object(frappe_module, "whitelist", lambda **_options: (lambda function: function), create=True):
			endpoints = load_endpoints()
		service = email_retry.EmailRetryService(deliveries=self.store, queue=self.queue, clock=lambda: self.now)
		with (
			patch.object(frappe_module, "has_permission", lambda *_args, **_kwargs: allowed, create=True),
			patch.object(endpoints.notification_email_retry, "site_email_retry", lambda: service),
		):
			return endpoints.retry_failed_notification_emails(event_key=event_key)

	def record(self, recipient):
		return next(row for row in self.store.rows.values() if row["recipient"] == recipient)


class TestCCP712RetryFailedRecipient(unittest.TestCase):
	def test_cc_p712_a_only_failed_recipient_is_retried_with_limit_and_backoff(self):
		site, other = TrialSite("a"), TrialSite("other")
		site.send_to_both()
		other.send_to_both()
		self.assertEqual(site.queue.sent, [site.good])

		# Backoff: the first retry waits 15 minutes after the first try.
		site.now = SENT_AT + datetime.timedelta(minutes=5)
		early = site.retry()
		self.assertEqual(early["retried"], [])
		self.assertEqual(early["waiting"], [{"recipient": site.bad, "retry_at": "2027-01-02T09:15:00"}])
		self.assertEqual(site.record(site.bad)["reason_code"], email_retry.RETRY_WAIT)

		waits = []
		for retry_number, wait in enumerate((15, 30, 60), start=1):
			site.now += datetime.timedelta(minutes=wait)
			self.assertEqual(site.retry()["retried"], [site.bad])
			waits.append(site.queue.rows[site.record(site.bad)["delivery_id"]]["status"])
			site.queue.flush()
			self.assertEqual(site.record(site.bad)["retry_count"], retry_number)
		self.assertEqual(waits, ["Not Sent"] * 3)

		# Limit: after three retries the row stays in "Error" and the record says why.
		site.now += datetime.timedelta(days=1)
		final = site.retry()
		self.assertEqual((final["retried"], final["exhausted"]), ([], [site.bad]))
		bad = site.record(site.bad)
		self.assertEqual((bad["status"], bad["reason_code"]), (deliveries.FAILED, email_retry.RETRY_LIMIT))
		self.assertEqual(len(site.queue.reopened), 3)
		# The other tenant's failed row is not touched.
		self.assertEqual(other.queue.reopened, [])

	def test_cc_p712_b_successful_recipient_gets_no_second_message(self):
		site = TrialSite("b")
		site.send_to_both()
		site.queue.failing.clear()
		site.now = SENT_AT + datetime.timedelta(hours=1)

		first_retry = site.retry()
		site.queue.flush()
		site.now += datetime.timedelta(hours=1)
		repeat = site.retry()
		site.queue.flush()

		self.assertEqual(first_retry["retried"], [site.bad])
		self.assertEqual(repeat, {"retried": [], "waiting": [], "exhausted": []})
		self.assertEqual(sorted(site.queue.sent), sorted([site.good, site.bad]))
		self.assertEqual(site.record(site.good).get("retry_count", 0), 0)
		self.assertEqual(site.record(site.good)["status"], deliveries.SENT)

	def test_cc_p712_caller_without_email_queue_right_is_refused(self):
		site = TrialSite("denied")
		site.send_to_both()
		site.now = SENT_AT + datetime.timedelta(hours=1)
		with self.assertRaises(sys.modules["frappe"].PermissionError):
			site.retry(allowed=False)
		with self.assertRaises(sys.modules["frappe"].ValidationError):
			site.retry(event_key=" ")
		self.assertEqual(site.queue.reopened, [])


if __name__ == "__main__":
	unittest.main()
