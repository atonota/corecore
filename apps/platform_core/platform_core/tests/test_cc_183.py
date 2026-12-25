# SPDX-License-Identifier: MIT
"""Verify deliveries independently at the receiver boundary."""

import base64
import hashlib
import hmac
import secrets
import time
import unittest
from unittest.mock import Mock
from uuid import UUID

from platform_core.sdk.webhooks import WebhookSender


class TestWebhookDelivery(unittest.TestCase):
	def setUp(self):
		self.key = secrets.token_bytes(32)
		self.request = Mock(return_value=Mock(status_code=200))
		self.sender = WebhookSender(self.key, request=self.request)

	def deliver(self, body):
		url = "https://cc-183.example.invalid/events"
		before = int(time.time())
		self.sender.send(url, body)
		args, kwargs = self.request.call_args
		self.assertEqual(args, ("POST", url))
		self.assertEqual(kwargs["body"], body)
		headers = kwargs["headers"]
		self.assertEqual(UUID(headers["webhook-id"]).version, 4)
		self.assertLessEqual(before, int(headers["webhook-timestamp"]))
		self.assertLessEqual(int(headers["webhook-timestamp"]), int(time.time()))
		return headers, kwargs["body"]

	def accepts(self, headers, body):
		prefix = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode()
		expected = hmac.new(self.key, prefix + body, hashlib.sha256).digest()
		version, signature = headers["webhook-signature"].split(",")
		return version == "v1" and hmac.compare_digest(expected, base64.b64decode(signature, validate=True))

	def test_receiver_accepts_original_notification(self):
		headers, body = self.deliver('{"durum": "gönderildi"}'.encode())
		self.assertTrue(self.accepts(headers, body))

	def test_receiver_rejects_changed_message(self):
		headers, body = self.deliver(b'{"count":1}')
		self.assertFalse(self.accepts(headers, body.replace(b"1", b"2")))
		for name in ("webhook-id", "webhook-timestamp"):
			with self.subTest(name=name):
				self.assertFalse(self.accepts({**headers, name: headers[name] + "0"}, body))
