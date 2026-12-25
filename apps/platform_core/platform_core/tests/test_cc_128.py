# SPDX-License-Identifier: MIT
"""CC-128: field data stays in the region that the company chose.

The company policy names the allowed regions in the site config. Each
approved model endpoint declares its region. The gateway sends a request only
to an endpoint in an allowed region and never falls back to another region.

Each case runs in its own sandbox with its own site config. No request reaches
a real provider. The fixture provider stands in for the provider network.
"""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

from platform_core.model_gateway import gateway, ledger, policy, providers, residency

EU_URL = "https://eu.provider.invalid"
US_URL = "https://us.provider.invalid"
LOCAL_URL = "http://model.internal.invalid"
MESSAGES = [{"role": "user", "content": "Summarize the fixture note for record FX-0001."}]


def _target(api, model, base_url, priority):
	return gateway.Target(
		SimpleNamespace(
			name=api,
			account="fixture-account",
			allowed_models="[]",
			enabled=1,
			health_status="healthy",
			priority=priority,
			weight=1,
			modified="fixture",
			base_url=base_url,
			auth_type="none",
			oauth_token_url="",
		),
		SimpleNamespace(name="fixture-account", enabled=1, has_monthly_budget=0, currency="USD"),
		SimpleNamespace(name="fixture-provider", enabled=1, adapter="fixture", default_url=""),
		SimpleNamespace(
			name=model,
			provider="fixture-provider",
			model_id=model + "-id",
			enabled=1,
			context_size=128,
			prices_known=0,
			cost_currency="USD",
			capabilities='["text"]',
			output_tokens_per_second=200,
		),
	)


def us_target():
	# The out-of-region model comes first, so a plain priority choice would pick it.
	return _target("us-api", "us-model", US_URL, 0)


def eu_target():
	return _target("eu-api", "eu-model", EU_URL, 1)


def site_config(regions):
	config = {
		"model_gateway_endpoints": {
			EU_URL: {"kind": "external", "region": "eu"},
			US_URL: {"kind": "external", "region": "us"},
			LOCAL_URL: {"kind": "local", "addresses": ["10.0.0.5"]},
		}
	}
	if regions is not None:
		config["ai_data_regions"] = regions
	return config


class FixtureProvider(providers.ModelProvider):
	"""Records every request it receives and answers with a fixed sample response."""

	capabilities = frozenset({providers.TEXT})
	sent: ClassVar[list] = []

	def send(self, model, request, **options):
		type(self).sent.append((self.endpoint.api, model))
		return {"text": "Fixture summary."}

	def to_result(self, model, raw):
		return providers.ModelResult(self.endpoint.api, model, raw["text"])


class Sandbox:
	"""Isolates one case: its own site config, ledger and provider boundary."""

	def __init__(self, regions, *targets):
		self.config = site_config(regions)
		self.targets = {target.api.name: target for target in targets}
		self.stack = ExitStack()

	def __enter__(self):
		targets = self.targets
		patches = [
			patch.object(gateway.frappe, "conf", self.config, create=True),
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(None, list(targets.values()))),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_target", side_effect=lambda api, _model: targets[api]),
			patch.object(gateway.frappe, "cache", Mock(get=Mock(return_value=None))),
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


class DataResidencyTests(unittest.TestCase):
	def setUp(self):
		FixtureProvider.sent = []

	def test_cc_128_a_request_goes_only_to_the_chosen_region(self):
		with Sandbox(["eu"], us_target(), eu_target()) as sandbox:
			answer = gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
		self.assertEqual(answer["api"], "eu-api")
		self.assertEqual(FixtureProvider.sent, [("eu-api", "eu-model-id")])
		self.assertEqual(sandbox.reserve.call_count, 1)
		self.assertEqual(sandbox.reserve.call_args.args[1].api.name, "eu-api")

	def test_cc_128_b_no_fallback_outside_the_region(self):
		with (
			Sandbox(["tr"], us_target(), eu_target()) as sandbox,
			self.assertRaises(policy.Denied) as failure,
		):
			gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
		self.assertEqual((failure.exception.status, failure.exception.code), (503, "region_unavailable"))
		self.assertEqual(FixtureProvider.sent, [])
		sandbox.reserve.assert_not_called()

	def test_without_a_company_region_policy_routing_is_unchanged(self):
		with Sandbox(None, us_target(), eu_target()):
			answer = gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
		self.assertEqual(answer["api"], "us-api")

	def test_endpoint_without_a_declared_region_is_excluded(self):
		local = _target("local-api", "local-model", LOCAL_URL, 0)
		with Sandbox(["eu"], local, eu_target()):
			answer = gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
		self.assertEqual(FixtureProvider.sent, [("eu-api", "eu-model-id")])
		self.assertEqual(answer["api"], "eu-api")

	def test_target_that_moves_out_of_the_region_is_not_used(self):
		# The fresh read before sending shows that the endpoint moved to another region.
		moved = eu_target()
		moved_now = _target("eu-api", "eu-model", US_URL, 1)
		with Sandbox(["eu"], moved) as sandbox, self.assertRaises(policy.Denied) as failure:
			with patch.object(gateway, "_target", return_value=moved_now):
				gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
		self.assertEqual(failure.exception.code, "region_unavailable")
		self.assertEqual(FixtureProvider.sent, [])
		sandbox.reserve.assert_not_called()


class RegionPolicyTests(unittest.TestCase):
	def policy_for(self, config):
		return residency.RegionPolicy(lambda key: config.get(key))

	def test_regions_are_normalized(self):
		self.assertEqual(
			self.policy_for({"ai_data_regions": [" EU ", "tr"]}).allowed(), frozenset({"eu", "tr"})
		)

	def test_no_policy_means_no_restriction(self):
		self.assertIsNone(self.policy_for({}).allowed())

	def test_invalid_policy_fails_closed(self):
		for invalid in ([], "eu", [""], [1], {"eu": True}):
			with self.subTest(invalid=invalid), self.assertRaises(policy.Denied) as failure:
				self.policy_for({"ai_data_regions": invalid}).allowed()
			self.assertEqual(
				(failure.exception.status, failure.exception.code), (503, "region_policy_invalid")
			)

	def test_region_comes_from_the_approved_endpoint(self):
		region = self.policy_for(site_config(["eu"]))
		self.assertEqual(region.region_of(EU_URL), "eu")
		self.assertIsNone(region.region_of(LOCAL_URL))
		self.assertIsNone(region.region_of("https://unknown.invalid"))
		self.assertTrue(region.permits(EU_URL))
		self.assertFalse(region.permits(US_URL))
		self.assertFalse(region.permits(LOCAL_URL))


if __name__ == "__main__":
	unittest.main()
