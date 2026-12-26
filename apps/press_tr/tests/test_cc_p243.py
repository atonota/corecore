# SPDX-License-Identifier: AGPL-3.0
import hashlib
import hmac
import importlib
import json
import secrets
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

APPS = Path(__file__).resolve().parents[2]
EMAIL = "reader@example.test"


class FakeProvider:
	def __init__(self, secret):
		self.secret = secret

	def report(self, event, timestamp=None):
		body = json.dumps(
			{"event": event, "email": EMAIL.upper(), "timestamp": timestamp or int(time.time())}
		).encode()
		return body, hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()


with patch.object(sys, "path", [str(APPS / "press_tr"), *sys.path]):
	FeedbackAccessTests = importlib.import_module("press_tr.outbound_email.test_feedback").FeedbackAccessTests


class FeedbackTest(FeedbackAccessTests, unittest.TestCase):
	def get_doc(self, record, key=None):
		if key is not None:
			return self.block
		return SimpleNamespace(insert=lambda **kwargs: self.rows.setdefault(record["address_key"], record))

	def setUp(self):
		self.enterContext(
			patch.object(sys, "path", [str(APPS / app) for app in ("press_tr", "platform_core")] + sys.path)
		)
		self.rows = {}
		secret = secrets.token_hex(32)
		self.provider = FakeProvider(secret)
		self.site = Mock(
			conf={"outbound_email_feedback_secret": secret},
			local=SimpleNamespace(site="cc-p243.example.test"),
			in_test=False,
			response={},
			whitelist=lambda **kwargs: lambda fn: fn,
		)
		self.site.db.exists.side_effect = lambda dt, key: isinstance(key, str) and key in self.rows
		self.site.db.get_value.return_value = 1
		self.block = Mock()
		self.block.delete.side_effect = self.rows.clear
		self.site.get_doc.side_effect = self.get_doc
		self.enterContext(
			patch.dict(
				sys.modules,
				{
					"frappe": self.site,
					"frappe.rate_limiter": SimpleNamespace(rate_limit=lambda **kwargs: lambda fn: fn),
				},
			)
		)
		for name in (
			"press_tr.outbound_email.hooks",
			"press_tr.outbound_email.feedback",
			"platform_core.notification_email",
		):
			sys.modules.pop(name, None)
		self.hooks = importlib.import_module("press_tr.outbound_email.hooks")
		self.mail = importlib.import_module("platform_core.notification_email")
		registry = importlib.import_module("press_tr.hooks")
		self.site.get_hooks.side_effect = lambda key: [getattr(registry, key)]
		self.site.get_attr.side_effect = lambda path: getattr(self.hooks, path.split(".")[-1])

	def report(self, event="hard_bounce", signed=True, timestamp=None):
		body, signature = self.provider.report(event, timestamp)
		self.site.request.get_data.return_value = body
		self.site.get_request_header.return_value = signature if signed else None
		importlib.import_module("press_tr.outbound_email.feedback").receive()

	def test_hard_bounce_blocks_once_and_operator_can_unblock(self):
		self.report()
		self.report()
		self.assertEqual(len(self.rows), 1)
		self.assertTrue(self.hooks.is_blocked(EMAIL))
		api = importlib.import_module("press_tr.outbound_email.feedback")
		self.site.only_for.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			api.unblock(EMAIL)
		self.assertTrue(self.hooks.is_blocked(EMAIL))
		self.site.only_for.side_effect = None
		api.unblock(EMAIL)
		self.assertFalse(self.hooks.is_blocked(EMAIL))

	def test_blocked_notification_never_enters_either_queue(self):
		self.report()
		args = dict(
			recipient=EMAIL, event_key="notice", notification={"subject": "Test", "message": "Test"}, args={}
		)
		self.assertFalse(self.mail.send_notification(**args))
		self.mail.enqueue_notification(**args, channels=("email",))
		self.site.sendmail.assert_not_called()
		self.site.enqueue.assert_not_called()

	def test_signature_does_not_authorize_a_changed_body(self):
		body, signature = self.provider.report("soft_bounce")
		self.site.request.get_data.return_value = body.replace(b"soft_bounce", b"hard_bounce")
		self.site.get_request_header.return_value = signature
		importlib.import_module("press_tr.outbound_email.feedback").receive()
		self.assertEqual(self.site.response["http_status_code"], 401)
		self.assertFalse(self.rows)

	def test_unsigned_returns_401(self):
		self.report(signed=False)
		self.assertEqual(self.site.response["http_status_code"], 401)
		self.assertFalse(self.rows)

	def test_stale_event_and_soft_bounce_do_not_block(self):
		self.report(timestamp=1)
		self.assertEqual(self.site.response["http_status_code"], 401)
		self.site.response.clear()
		self.report("soft_bounce")
		self.assertFalse(self.site.response)
		self.assertFalse(self.rows)

	def test_complaint_stops_already_queued_marketing_mail(self):
		self.report("complaint")
		queue = Mock()
		self.hooks.send_queued(queue, "sender@example.test", f"Reader <{EMAIL}>", b"test")
		queue.get_email_account.assert_not_called()
