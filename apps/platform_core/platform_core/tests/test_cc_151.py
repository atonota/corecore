# SPDX-License-Identifier: MIT
"""Exercise the model circuit through the normal completion path."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.api import model as model_api
from platform_core.model_gateway import adapters, gateway, providers

# The real client, kept before any case replaces it. It maps provider failures (CC-147).
REAL_CLIENT_COMPLETE = providers.ProviderClient.complete
SAMPLE_SECRET = "fixture-secret-cc151"


class LeakyProvider(providers.ModelProvider):
	"""A sample provider whose own error text holds a secret."""

	capabilities = frozenset({providers.TEXT})

	def send(self, model, request, **options):
		raise RuntimeError(f"503 from https://provider.invalid with key {SAMPLE_SECRET}")

	def to_result(self, model, raw):
		raise AssertionError("never reached")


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
			SimpleNamespace(name="account", enabled=True, has_monthly_budget=False),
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

	def retry_after(self):
		with self.assertRaises(gateway.Denied) as caught:
			self.call()
		self.assertEqual(caught.exception.code, "provider_unavailable")
		return caught.exception.retry_after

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

	def test_open_circuit_reports_its_remaining_seconds(self):
		# (a) While the model is stopped, retry_after is the rest of the stop.
		self.assertIsNone(self.retry_after())
		self.assertIsNone(self.retry_after())
		self.assertEqual(self.retry_after(), gateway.COOLDOWN)
		self.now += 20
		self.assertEqual(self.retry_after(), gateway.COOLDOWN - 20)
		self.assertEqual(self.send.call_count, 3)

	def test_closed_circuit_uses_the_provider_wait(self):
		# (b) A rate limit is the wait the provider asked for. The circuit stays closed.
		self.send.side_effect = adapters.GatewayError("rate_limit")
		self.assertEqual(self.retry_after(), gateway.COOLDOWN)
		self.assertNotIn(
			gateway.frappe.cache.make_key("model_gateway:circuit:" + '["api", "model"]'), self.cache
		)

	def test_target_free_right_now_gets_no_retry_after(self):
		# One failure neither stops the model nor sets a wait, so the next call may go now.
		self.assertIsNone(self.retry_after())
		self.send.side_effect = None
		self.send.return_value = self.reply
		self.assertEqual(self.call(), "ok")

	def test_larger_of_circuit_and_provider_wait_wins(self):
		# (c) With both waits known, the larger one is reported.
		self.trip()
		cooldown_key = gateway._cache_key("api")
		self.cache[cooldown_key] = self.now + 90
		self.assertEqual(self.retry_after(), 90)
		self.cache[cooldown_key] = self.now + 10
		self.assertEqual(self.retry_after(), gateway.COOLDOWN)

	def test_open_circuit_answer_has_only_the_common_code(self):
		# (d) The provider's own text never reaches the answer, also while the model is stopped.
		local = SimpleNamespace(
			request=None, response=SimpleNamespace(http_status_code=200), response_headers={}
		)
		self.enterContext(patch.object(providers.ProviderClient, "complete", REAL_CLIENT_COMPLETE))
		self.enterContext(patch.object(gateway, "_provider_class", return_value=LeakyProvider))
		self.enterContext(patch.object(model_api.policy, "require_session"))
		self.enterContext(patch.object(model_api.frappe, "local", local))
		answers = [
			model_api._respond(
				lambda: gateway.complete("cc-151", [{"role": "user", "content": "test"}], limit=10)
			)
			for _attempt in range(4)
		]
		self.assertEqual(answers[:2], [{"error": "provider_unavailable"}] * 2)
		self.assertEqual(answers[2], {"error": "provider_unavailable", "retry_after": gateway.COOLDOWN})
		self.assertEqual(answers[3], {"error": "provider_unavailable", "retry_after": gateway.COOLDOWN})
		self.assertEqual(local.response.http_status_code, 503)
		self.assertEqual(local.response_headers["Retry-After"], str(gateway.COOLDOWN))
		self.assertNotIn(SAMPLE_SECRET, repr(answers))
		self.assertNotIn("provider.invalid", repr(answers))
		failure_codes = {call.kwargs.get("failure_code") for call in gateway.ledger.finish.call_args_list}
		self.assertEqual(failure_codes, {"upstream"})
