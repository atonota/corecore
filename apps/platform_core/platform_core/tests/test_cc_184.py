# SPDX-License-Identifier: MIT
"""Exercise bounded delivery without a network connection or real delays."""

import unittest
from unittest.mock import Mock, call

from platform_core.net.safe_fetch import FetchError
from platform_core.sdk.webhooks import WebhookSender


class TestDeliveryRetries(unittest.TestCase):
	def setUp(self):
		self.request = Mock()
		self.wait = Mock()
		self.review = Mock()
		self.sender = WebhookSender(b"x" * 32, request=self.request, wait=self.wait, review=self.review)

	def test_success_on_third_attempt_stops_retries(self):
		success = Mock(status_code=204)
		self.request.side_effect = [FetchError("offline"), Mock(status_code=503), success]
		response = self.sender.send("https://cc-184.example.invalid/recovered", b'{"id":1}')
		self.assertIs(response, success)
		self.assertEqual(self.request.call_count, 3)
		self.assertEqual(self.wait.call_args_list, [call(1), call(2)])
		self.review.assert_not_called()
		ids = {attempt.kwargs["headers"]["webhook-id"] for attempt in self.request.call_args_list}
		self.assertEqual(len(ids), 1)

	def test_three_failures_send_once_to_review(self):
		self.request.return_value = Mock(status_code=500)
		response = self.sender.send("https://cc-184.example.invalid/failed", b'{"id":2}')
		self.assertEqual(response.status_code, 500)
		self.assertEqual(self.request.call_count, 3)
		self.assertEqual(self.wait.call_args_list, [call(1), call(2)])
		self.review.assert_called_once_with(self.request.call_args.kwargs["headers"]["webhook-id"], 500)

	def test_transport_failure_is_recorded_before_propagation(self):
		self.request.side_effect = FetchError("offline")
		with self.assertRaises(FetchError):
			self.sender.send("https://cc-184.example.invalid/offline", b'{"id":3}')
		self.assertEqual(self.request.call_count, 3)
		self.assertEqual(self.wait.call_args_list, [call(1), call(2)])
		self.review.assert_called_once_with(self.request.call_args.kwargs["headers"]["webhook-id"], None)
