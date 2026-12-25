# SPDX-License-Identifier: MIT
"""CC-147: a model failure reaches the user as one plain result, without secrets.

Each case runs in its own sandbox. No request reaches a real provider.
The provider boundary answers with fixed sample failures.
"""

import logging
import unittest
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from platform_core.api import model
from platform_core.model_gateway import adapters, gateway, ledger, policy, providers
from platform_core.model_gateway.tests.contract_validation import GatewayContract

MESSAGES = [{"role": "user", "content": "Summarize the fixture note."}]
COMPLETE_PATH = "/api/method/platform_core.api.model.complete"
# A made-up key. It is joined at run time so secret scanners do not read it as real.
SAMPLE_KEY = "-".join(("sk", "live", "cc147", "0123456789abcdef"))
SAMPLE_URL = f"https://cc147-user:{SAMPLE_KEY}@provider.invalid/v1/chat"


def _target():
	return gateway.Target(
		SimpleNamespace(
			name="fixture-api",
			account="fixture-account",
			allowed_models="[]",
			enabled=1,
			health_status="healthy",
			priority=0,
			weight=1,
			modified="fixture",
			base_url="https://provider.invalid",
			auth_type="none",
		),
		SimpleNamespace(name="fixture-account", enabled=1, has_monthly_budget=0, currency="USD"),
		SimpleNamespace(name="fixture-provider", enabled=1, adapter="openai", default_url=""),
		SimpleNamespace(
			name="fixture-model",
			provider="fixture-provider",
			model_id="fixture-model-id",
			enabled=1,
			context_size=128,
			prices_known=0,
			cost_currency="USD",
			capabilities="[]",
			output_tokens_per_second=200,
		),
	)


class FixtureCache:
	"""Keeps cooldowns of one case in memory instead of Redis."""

	def __init__(self):
		self.values = {}

	def make_key(self, key):
		return key

	def get(self, key):
		return self.values.get(key)

	def set(self, key, deadline, ex=None):
		self.values[key] = deadline

	def delete(self, key):
		self.values.pop(key, None)

	def lock(self, key, timeout=None):
		# One case runs in one thread, so the model circuit lock always succeeds (CC-151).
		return SimpleNamespace(acquire=lambda **kwargs: True, release=lambda: None)


_MISSING = object()


@contextmanager
def _local_value(name, replacement):
	"""Set one frappe.local value for a case and put the old state back.

	patch.object(create=True) would delete a value frappe.local already had.
	"""
	previous = getattr(frappe.local, name, _MISSING)
	setattr(frappe.local, name, replacement)
	try:
		yield replacement
	finally:
		if previous is _MISSING:
			delattr(frappe.local, name)
		else:
			setattr(frappe.local, name, previous)


class LogRecords(logging.Handler):
	"""Keeps the gateway log lines of one case."""

	def __init__(self):
		super().__init__(logging.DEBUG)
		self.lines = []

	def emit(self, record):
		self.lines.append(record.getMessage())


class Sandbox:
	"""Isolates one case. The site, the ledger and the provider boundary are replaced.

	failure is what the provider boundary raises for this case.
	"""

	def __init__(self, failure):
		self.failure = failure
		self.target = _target()
		self.cache = FixtureCache()
		self.headers = {}
		self.stack = ExitStack()

	def __enter__(self):
		target = self.target
		patches = [
			_local_value("request", object()),
			_local_value("response", frappe._dict()),
			_local_value("response_headers", self.headers),
			_local_value("db", Mock()),
			patch.object(policy, "require_session"),
			patch.object(policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "_turn_setting", side_effect=lambda _key, _low, high: high),
			patch.object(gateway, "route_targets", return_value=(None, [target])),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_target", return_value=target),
			patch.object(gateway, "_set_health"),
			patch.object(gateway.frappe, "cache", self.cache),
			patch.object(gateway.policy, "outbound", side_effect=lambda _b, _o, _r, request: request),
			patch.object(gateway.Target, "endpoint", lambda self: SimpleNamespace(api=self.api.name)),
			patch.object(gateway, "_reserve", return_value="fixture-log"),
			patch.object(ledger, "is_pending", return_value=True),
		]
		for replacement in patches:
			self.stack.enter_context(replacement)
		self.finish = self.stack.enter_context(patch.object(ledger, "finish"))
		self.send = self.stack.enter_context(patch.object(adapters, "complete", side_effect=self.failure))
		return self

	def __exit__(self, *exc):
		return self.stack.__exit__(*exc)


class ModelFailureTests(unittest.TestCase):
	def test_cc_147_a_sample_outage_shows_retry_information(self):
		# A sample provider outage: the HTTP adapter reports a 5xx answer as "upstream".
		# The model may be tried again at once until its circuit stops it (CC-151).
		with Sandbox(adapters.GatewayError("upstream")) as sandbox:
			early = [model.complete("fixture-route", MESSAGES) for _attempt in range(2)]
			self.assertNotIn("Retry-After", sandbox.headers)
			body = model.complete("fixture-route", MESSAGES)
			status = frappe.local.response.http_status_code
		self.assertEqual(early, [{"error": "provider_unavailable"}] * 2)
		self.assertEqual(status, 503)
		self.assertEqual(body["error"], "provider_unavailable")
		self.assertTrue(1 <= body["retry_after"] <= gateway.COOLDOWN)
		self.assertEqual(sandbox.headers["Retry-After"], str(body["retry_after"]))
		self.assertEqual(sandbox.send.call_count, gateway.FAILURE_THRESHOLD)
		GatewayContract().validate_response(COMPLETE_PATH, "POST", 503, {"message": body})

	def test_cc_147_b_provider_error_with_a_key_never_reaches_the_client(self):
		failure = RuntimeError(f"401 Unauthorized: invalid api key {SAMPLE_KEY} for {SAMPLE_URL}")
		logs = LogRecords()
		gateway_logger = logging.getLogger("platform_core.model_gateway")
		gateway_logger.addHandler(logs)
		self.addCleanup(gateway_logger.removeHandler, logs)
		with Sandbox(failure) as sandbox:
			body = model.complete("fixture-route", MESSAGES)
			status = frappe.local.response.http_status_code
		self.assertEqual(status, 503)
		self.assertEqual(body["error"], "provider_unavailable")
		visible = repr((body, sandbox.headers, logs.lines, sandbox.finish.call_args))
		self.assertNotIn(SAMPLE_KEY, visible)
		self.assertNotIn("cc147-user", visible)
		self.assertNotIn("provider.invalid", visible)
		self.assertEqual(sandbox.finish.call_args.kwargs["failure_code"], "upstream")
		GatewayContract().validate_response(COMPLETE_PATH, "POST", 503, {"message": body})

	def test_unknown_failure_code_from_a_provider_becomes_a_known_code(self):
		with Sandbox(adapters.GatewayError(SAMPLE_KEY)) as sandbox:
			body = model.complete("fixture-route", MESSAGES)
		self.assertNotIn(SAMPLE_KEY, repr(body))
		self.assertEqual(sandbox.finish.call_args.kwargs["failure_code"], "upstream")

	def test_failure_without_a_cooldown_has_no_retry_information(self):
		# A malformed answer is not an outage, so no wait time is promised.
		with Sandbox(adapters.GatewayError("invalid_response")) as sandbox:
			body = model.complete("fixture-route", MESSAGES)
		self.assertEqual(body, {"error": "provider_unavailable"})
		self.assertNotIn("Retry-After", sandbox.headers)

	def test_common_failure_maps_error_types_and_drops_the_message(self):
		import requests

		cases = [
			(TimeoutError(SAMPLE_KEY), "timeout"),
			(requests.ReadTimeout(SAMPLE_KEY), "timeout"),
			(requests.ConnectTimeout(SAMPLE_KEY), "connect_failed"),
			(ConnectionRefusedError(SAMPLE_KEY), "connect_failed"),
			(requests.ConnectionError(SAMPLE_KEY), "connect_failed"),
			(ValueError(SAMPLE_KEY), "upstream"),
			(adapters.GatewayError("rate_limit"), "rate_limit"),
			(adapters.GatewayError(SAMPLE_KEY), "upstream"),
		]
		for error, code in cases:
			with self.subTest(error=type(error).__name__, code=code):
				failure = providers.common_failure(error)
				self.assertIsInstance(failure, adapters.GatewayError)
				self.assertEqual((failure.code, str(failure)), (code, code))
				self.assertNotIn(SAMPLE_KEY, repr(failure.args))


if __name__ == "__main__":
	unittest.main()
