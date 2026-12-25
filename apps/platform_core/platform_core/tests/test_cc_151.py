# SPDX-License-Identifier: MIT
"""Exercise the model circuit through the normal completion path."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.model_gateway import adapters, gateway


class ModelCircuitTests(unittest.TestCase):
	def setUp(self):
		self.now = 1000
		self.cache = {}
		lock = Lock()
		cache = Mock(make_key=str, get=self.cache.get)
		cache.set.side_effect = lambda key, payload, **kwargs: self.cache.update({key: payload})
		cache.delete.side_effect = lambda key: self.cache.pop(key, None)
		cache.lock.return_value.acquire.side_effect = lambda **kwargs: lock.acquire(timeout=1)
		cache.lock.return_value.release.side_effect = lock.release
		self.enterContext(patch.object(gateway.frappe, "cache", cache))
		self.enterContext(patch.object(gateway.frappe, "conf", {}))
		self.enterContext(patch.object(gateway, "time", lambda: self.now))
		target = gateway.Target(
			SimpleNamespace(
				name="api",
				enabled=True,
				health_status="healthy",
				priority=1,
				weight=1,
				base_url="https://example.test",
				auth_type="none",
			),
			SimpleNamespace(enabled=True, has_monthly_budget=False),
			SimpleNamespace(enabled=True),
			SimpleNamespace(
				name="model",
				model_id="model",
				enabled=True,
				context_size=1024,
				prices_known=False,
				capabilities="[]",
				output_tokens_per_second=100,
			),
		)
		for owner, name in (
			(gateway, "require_enabled"),
			(gateway, "_require_clean_transaction"),
			(gateway, "_set_health"),
			(gateway.policy, "require_user"),
			(gateway.conversation, "session_id"),
			(gateway.Target, "endpoint"),
			(gateway.ledger, "finish"),
			(gateway.ledger, "is_pending"),
		):
			self.enterContext(patch.object(owner, name))
		self.enterContext(patch.object(gateway, "route_targets", return_value=(None, [target])))
		self.enterContext(patch.object(gateway, "_target", return_value=target))
		self.enterContext(patch.object(gateway.policy, "outbound", lambda base, oauth, route, req: req))
		self.reserve = self.enterContext(patch.object(gateway, "_reserve"))
		self.send = self.enterContext(patch.object(gateway.providers.ProviderClient, "complete"))
		self.send.side_effect = adapters.GatewayError("upstream")
		self.reply = Mock()
		self.reply.as_dict.return_value = {"text": "ok", "usage": {}}

	def call(self):
		return gateway.complete("cc-151", [{"role": "user", "content": "test"}], limit=10)["text"]

	def denied(self):
		with self.assertRaises(gateway.Denied) as caught:
			self.call()
		self.assertEqual(caught.exception.code, "provider_unavailable")

	def trip(self):
		for _attempt in range(3):
			self.denied()
		self.assertEqual(self.send.call_count, 3)

	def test_successful_probe_reopens_model(self):
		self.trip()
		self.now += 59
		self.denied()
		self.assertEqual(self.reserve.call_count, 3)
		self.now += 1
		self.send.side_effect = None
		self.send.return_value = self.reply
		self.assertEqual(self.call(), "ok")
		self.assertEqual(self.call(), "ok")

	def test_success_breaks_failure_streak(self):
		failure = adapters.GatewayError("upstream")
		self.send.side_effect = [failure, failure, self.reply, failure, failure, self.reply]
		for _attempt in range(2):
			self.denied()
			self.denied()
			self.assertEqual(self.call(), "ok")

	def test_burst_during_cooldown_and_probe(self):
		self.trip()
		started, finish = Event(), Event()

		def probe(*args, **kwargs):
			started.set()
			self.assertTrue(finish.wait(5))
			raise adapters.GatewayError("upstream")

		with ThreadPoolExecutor(max_workers=8) as pool:
			list(pool.map(lambda _index: self.denied(), range(32)))
			self.now += 60
			self.send.side_effect = probe
			pending = pool.submit(self.denied)
			try:
				self.assertTrue(started.wait(2))
				list(pool.map(lambda _index: self.denied(), range(32)))
			finally:
				finish.set()
			pending.result()
		self.denied()
		self.assertEqual(self.reserve.call_count, 4)
		self.assertEqual(self.send.call_count, 4)
