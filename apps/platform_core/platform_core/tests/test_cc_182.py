# SPDX-License-Identifier: MIT
"""CC-182: an event subscription only receives events of its own company.

Expected behaviour comes from task CC-182:

- CC-182-A: site A publishes a create event. The A subscriber gets exactly one delivery.
- CC-182-B: site B subscribes to the same event name. The B receiver gets no delivery.

Each case has its own subscriptions, keys, addresses and transport stub. The transport stands in
for the HTTPS client, so no request leaves the machine.
"""

import json
import secrets
import unittest
from unittest.mock import Mock

from platform_core.sdk.webhooks import EventPublisher, EventSubscription

EVENT = "record.created"


def subscription(company: str, url: str, event: str = EVENT) -> EventSubscription:
	return EventSubscription(event=event, company=company, url=url, key=secrets.token_bytes(32))


class TestCC182EventSubscriptionScope(unittest.TestCase):
	def test_a_site_create_event_reaches_a_subscriber_once(self):
		request = Mock()
		a = subscription("cc182-a-sirketi", "https://cc182-a.example.invalid/events")
		b = subscription("cc182-b-sirketi", "https://cc182-b.example.invalid/events")
		other_event = subscription("cc182-a-sirketi", "https://cc182-a2.example.invalid/x", "record.deleted")
		publisher = EventPublisher([a, b, other_event], request=request)
		body = json.dumps({"type": EVENT, "data": {"name": "CC182-A-0001"}}).encode()

		publisher.publish(EVENT, "cc182-a-sirketi", body)

		self.assertEqual(request.call_count, 1)
		args, kwargs = request.call_args
		self.assertEqual(args, ("POST", a.url))
		self.assertEqual(kwargs["body"], body)

	def test_b_subscription_to_same_event_receives_nothing_from_a(self):
		request = Mock()
		b = subscription("cc182-b-sirketi", "https://cc182-b.example.invalid/events")
		publisher = EventPublisher([b], request=request)

		publisher.publish(EVENT, "cc182-a-sirketi", b'{"type":"record.created"}')

		request.assert_not_called()

	def test_company_and_event_are_required(self):
		publisher = EventPublisher([], request=Mock())
		for event, company in (("", "cc182-a-sirketi"), (EVENT, ""), (EVENT, None)):
			with self.subTest(event=event, company=company), self.assertRaises(ValueError):
				publisher.publish(event, company, b"{}")


if __name__ == "__main__":
	unittest.main()
