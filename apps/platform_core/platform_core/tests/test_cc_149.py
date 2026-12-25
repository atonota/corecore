# SPDX-License-Identifier: MIT
"""Exercise route failover with sample replies and no network access."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.model_gateway import adapters, gateway, policy
from platform_core.tests.test_cc_145 import FixtureProvider, Sandbox, text_only_target, vision_target


class TestFailover(unittest.TestCase):
	def setUp(self):
		targets = [text_only_target(), vision_target()]
		self.route = SimpleNamespace(
			selection_mode="priority", required_capabilities="[]", data_policy="masked"
		)
		outbound = policy.outbound
		self.sandbox = self.enterContext(Sandbox(*targets))
		gateway.route_targets.return_value = (self.route, targets)
		policy.outbound.side_effect = outbound
		self.destinations = self.enterContext(patch.object(policy, "connection_policy"))
		self.enterContext(patch.object(gateway, "_set_health"))
		self.send = self.enterContext(patch.object(FixtureProvider, "send"))

	def complete(self):
		messages = [{"role": "user", "content": "Contact sample@example.com"}]
		return gateway.complete("cc-149", messages, provider_class=FixtureProvider)

	def test_temporary_failure_returns_one_answer_with_the_same_masked_request(self):
		self.destinations.side_effect = [("external",), ("external",)]
		self.send.side_effect = [adapters.GatewayError("upstream"), {"text": "Sample answer"}]

		answer = self.complete()

		self.assertEqual((answer["model"], answer["text"]), ("vision-model-id", "Sample answer"))
		first, second = self.send.call_args_list
		self.assertEqual(first.args[0], "text-model-id")
		self.assertEqual(first.args[1], second.args[1])
		self.assertNotIn("sample@example.com", second.args[1].messages[0]["content"])

	def test_local_only_request_cannot_fail_over_to_an_external_model(self):
		self.route.data_policy = "local_only"
		self.destinations.side_effect = [("local",), ("external",)]
		self.send.side_effect = adapters.GatewayError("upstream")

		with self.assertRaises(policy.Denied) as denied:
			self.complete()

		self.assertEqual(denied.exception.code, "data_policy_denied")
		self.send.assert_called_once()
		self.sandbox.reserve.assert_called_once()

	def test_policy_denial_stops_before_another_model(self):
		self.route.data_policy = "local_only"
		self.destinations.side_effect = [("external",), ("local",)]
		self.send.return_value = {"text": "Unexpected answer"}

		with self.assertRaises(policy.Denied) as denied:
			self.complete()

		self.assertEqual((denied.exception.status, denied.exception.code), (403, "data_policy_denied"))
		self.destinations.assert_called_once()
		self.sandbox.reserve.assert_not_called()
		self.send.assert_not_called()
