# SPDX-License-Identifier: MIT
"""CC-152: the model answer cache is kept apart by company and access.

Each case runs in its own sandbox with its own in-memory cache.
No request reaches a real provider. The provider returns sample answers.
"""

import fnmatch
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from platform_core.model_gateway import gateway, ledger, providers, response_cache

MESSAGES = [{"role": "user", "content": "Summarize the fixture note."}]
ROUTE = SimpleNamespace(
	name="fixture-route",
	enabled=1,
	required_role="Fixture Reader",
	data_policy="masked",
	modified="v1",
	selection_mode="priority",
	cost_currency="USD",
	required_capabilities="[]",
)


def fixture_target():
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
		SimpleNamespace(name="fixture-provider", enabled=1, adapter="fixture", default_url=""),
		SimpleNamespace(
			name="fixture-model",
			provider="fixture-provider",
			model_id="fixture-model-id",
			enabled=1,
			context_size=128,
			prices_known=0,
			cost_currency="USD",
			capabilities='["text"]',
			output_tokens_per_second=200,
		),
	)


class FixtureProvider(providers.ModelProvider):
	"""Answers with a new numbered sample text on every call."""

	capabilities = frozenset({providers.TEXT})
	sent: ClassVar[list] = []

	def send(self, model, request, **options):
		type(self).sent.append(request)
		return {"text": f"Sample answer {len(type(self).sent)}."}

	def to_result(self, model, raw):
		return providers.ModelResult(self.endpoint.api, model, raw["text"])


class MemoryCache:
	"""Stands in for the site Redis cache."""

	def __init__(self):
		self.values = {}

	def get_value(self, key, *args, **kwargs):
		return self.values.get(key)

	def set_value(self, key, entry, *args, **kwargs):
		self.values[key] = entry

	def delete_keys(self, prefix):
		for key in fnmatch.filter(list(self.values), prefix + "*"):
			del self.values[key]

	def get(self, key):
		return None

	def set(self, key, value, *args, **kwargs):
		# Cooldowns and model circuits are not part of these cases (CC-151).
		pass

	def delete(self, key):
		pass

	def lock(self, key, *args, **kwargs):
		return SimpleNamespace(acquire=lambda **kwargs: True, release=lambda: None)

	def make_key(self, key):
		return key


class Sandbox:
	"""Isolates one case: its own cache, user, roles, company and provider boundary."""

	def __init__(self, roles, company="Fixture Company A", seconds=300):
		self.roles = set(roles)
		self.company = company
		self.cache = MemoryCache()
		self.seconds = seconds
		self.stack = ExitStack()

	def __enter__(self):
		frappe = gateway.frappe
		patches = [
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(ROUTE, [fixture_target()])),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_target", side_effect=lambda _api, _model: fixture_target()),
			patch.object(frappe, "cache", self.cache),
			patch.object(frappe, "conf", {response_cache.SETTING: self.seconds}),
			patch.object(frappe, "session", SimpleNamespace(user="reader@example.invalid")),
			patch.object(frappe, "get_roles", side_effect=lambda _user=None: sorted(self.roles)),
			patch.object(
				frappe.defaults, "get_user_default", side_effect=lambda _key, _user=None: self.company
			),
			patch.object(gateway.policy, "outbound", side_effect=lambda _b, _o, _r, request: request),
			patch.object(gateway.Target, "endpoint", lambda self: SimpleNamespace(api=self.api.name)),
			patch.object(ledger, "is_pending", return_value=True),
			patch.object(ledger, "finish"),
		]
		for replacement in patches:
			self.stack.enter_context(replacement)
		self.reserve = self.stack.enter_context(patch.object(gateway, "_reserve", return_value="fixture-log"))
		return self

	def __exit__(self, *exc):
		return self.stack.__exit__(*exc)

	def ask(self):
		return gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)


class ResponseCacheByAccessTests(unittest.TestCase):
	def setUp(self):
		FixtureProvider.sent = []

	def test_cc_152_a_second_read_with_same_access_reuses_answer(self):
		with Sandbox({"Fixture Reader"}) as sandbox:
			first = sandbox.ask()
			second = sandbox.ask()
		self.assertEqual(first["text"], "Sample answer 1.")
		self.assertEqual(second, first)
		self.assertEqual(len(FixtureProvider.sent), 1)
		self.assertEqual(sandbox.reserve.call_count, 1)

	def test_cc_152_b_same_request_after_role_change_never_serves_old_answer(self):
		with Sandbox({"Fixture Reader"}) as sandbox:
			before = sandbox.ask()
			old_keys = set(sandbox.cache.values)
			sandbox.roles = {"Fixture Reader", "Fixture Approver"}
			after = sandbox.ask()
		self.assertEqual(before["text"], "Sample answer 1.")
		self.assertEqual(after["text"], "Sample answer 2.")
		self.assertEqual(len(FixtureProvider.sent), 2)
		# The entry of the old access version is deleted, not only skipped.
		stale = old_keys - set(sandbox.cache.values)
		self.assertEqual(len(stale), 1)
		self.assertFalse(any(key.endswith(":access") for key in stale))

	def test_other_company_does_not_read_the_entry(self):
		with Sandbox({"Fixture Reader"}) as sandbox:
			sandbox.ask()
			sandbox.company = "Fixture Company B"
			answer = sandbox.ask()
		self.assertEqual(answer["text"], "Sample answer 2.")
		self.assertEqual(len(FixtureProvider.sent), 2)

	def test_key_holds_company_and_access_version(self):
		with Sandbox({"Fixture Reader"}) as sandbox:
			sandbox.ask()
			slot = response_cache.Slot(
				ROUTE, gateway.policy.parse(MESSAGES, None, None, 1024), FixtureProvider
			)
			company_part = response_cache._digest({"company": "Fixture Company A"})
			version = response_cache.access_version("reader@example.invalid", ROUTE)
		self.assertIn(":" + company_part + ":" + version + ":", slot.key)
		self.assertIn(slot.key, sandbox.cache.values)

	def test_cache_is_off_without_the_site_setting(self):
		with Sandbox({"Fixture Reader"}, seconds=0) as sandbox:
			sandbox.ask()
			sandbox.ask()
		self.assertEqual(len(FixtureProvider.sent), 2)
		self.assertEqual(sandbox.cache.values, {})

	def test_route_change_is_an_access_change(self):
		changed = SimpleNamespace(**{**vars(ROUTE), "required_role": "Fixture Approver"})
		with Sandbox({"Fixture Reader", "Fixture Approver"}):
			self.assertNotEqual(
				response_cache.access_version("reader@example.invalid", ROUTE),
				response_cache.access_version("reader@example.invalid", changed),
			)
