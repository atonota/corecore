# SPDX-License-Identifier: MIT
"""CC-143: the gateway takes its provider class from outside and returns one result type.

Each case runs in its own sandbox. No request reaches a real provider.
The sample providers answer with fixed fixture responses.
"""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

from platform_core.model_gateway import gateway, ledger, policy, providers

MESSAGES = [{"role": "user", "content": "Summarize the fixture note."}]
TOOLS = [{"name": "lookup_note", "parameters": {"type": "object", "properties": {}}}]


def _target(adapter):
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
		SimpleNamespace(name="fixture-provider", enabled=1, adapter=adapter, default_url=""),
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


class SampleTextProvider(providers.ModelProvider):
	"""A provider whose fixture response nests the text under "output"."""

	capabilities = frozenset({"text", "tools", "json_schema"})
	started: ClassVar[list] = []

	def __init__(self, endpoint):
		super().__init__(endpoint)
		type(self).started.append(endpoint)

	def send(self, model, request, **options):
		return {"output": {"text": "Fixture summary."}, "tokens": {"in": 7, "out": 3}, "calls": []}

	def to_result(self, model, raw):
		return providers.ModelResult(
			api=self.endpoint.api,
			model=model,
			text=raw["output"]["text"],
			tool_calls=tuple(raw["calls"]),
			input_tokens=raw["tokens"]["in"],
			output_tokens=raw["tokens"]["out"],
		)


class SampleChoiceProvider(providers.ModelProvider):
	"""A provider whose fixture response lists choices and counts usage separately."""

	capabilities = frozenset({"text", "tools", "json_schema"})
	started: ClassVar[list] = []

	def __init__(self, endpoint):
		super().__init__(endpoint)
		type(self).started.append(endpoint)

	def send(self, model, request, **options):
		return {
			"choices": [{"message": {"content": "Fixture summary.", "tool_calls": []}}],
			"usage": {"prompt_tokens": 7, "completion_tokens": 3},
		}

	def to_result(self, model, raw):
		message = raw["choices"][0]["message"]
		return providers.ModelResult(
			api=self.endpoint.api,
			model=model,
			text=message["content"],
			tool_calls=tuple(message["tool_calls"]),
			input_tokens=raw["usage"]["prompt_tokens"],
			output_tokens=raw["usage"]["completion_tokens"],
		)


class TextOnlyProvider(providers.ModelProvider):
	"""A provider that cannot call tools. It must never be started for a tool request."""

	capabilities = frozenset({"text"})
	started: ClassVar[list] = []

	def __init__(self, endpoint):
		super().__init__(endpoint)
		type(self).started.append(endpoint)

	def send(self, model, request, **options):
		raise AssertionError("An unsupported provider must not be called")

	def to_result(self, model, raw):
		raise AssertionError("An unsupported provider must not be called")


class Sandbox:
	"""Isolates one case: it replaces the site, the ledger and the network boundary."""

	def __init__(self, adapter="fixture"):
		self.target = _target(adapter)
		self.stack = ExitStack()

	def __enter__(self):
		target = self.target
		patches = [
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(None, [target])),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_target", return_value=target),
			patch.object(gateway.frappe, "cache", Mock(get=Mock(return_value=None))),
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


class ProviderInterfaceTests(unittest.TestCase):
	def setUp(self):
		for provider in (SampleTextProvider, SampleChoiceProvider, TextOnlyProvider):
			provider.started = []

	def test_cc_143_a_two_sample_providers_return_the_same_result_shape(self):
		results = []
		for provider_class in (SampleTextProvider, SampleChoiceProvider):
			with self.subTest(provider=provider_class.__name__), Sandbox():
				results.append(
					gateway.complete("fixture-route", MESSAGES, tools=TOOLS, provider_class=provider_class)
				)
		self.assertEqual(len(SampleTextProvider.started), 1)
		self.assertEqual(len(SampleChoiceProvider.started), 1)
		first, second = results
		self.assertEqual(first, second)
		self.assertEqual(set(first), {"api", "model", "text", "tool_calls", "usage"})
		self.assertEqual(first["text"], "Fixture summary.")
		self.assertEqual(first["model"], "fixture-model-id")
		self.assertEqual(first["tool_calls"], [])
		self.assertEqual(first["usage"], {"input": 7, "output": 3})

	def test_cc_143_b_unsupported_capability_does_not_start_the_model(self):
		with Sandbox() as sandbox, self.assertRaises(policy.Denied) as failure:
			gateway.complete("fixture-route", MESSAGES, tools=TOOLS, provider_class=TextOnlyProvider)
		self.assertEqual((failure.exception.status, failure.exception.code), (400, "unsupported_capability"))
		self.assertEqual(TextOnlyProvider.started, [])
		sandbox.reserve.assert_not_called()

	def test_text_only_provider_still_answers_a_text_request(self):
		class TextAnswer(TextOnlyProvider):
			def send(self, model, request, **options):
				return "Fixture text."

			def to_result(self, model, raw):
				return providers.ModelResult(self.endpoint.api, model, raw, (), None, None)

		with Sandbox():
			answer = gateway.complete("fixture-route", MESSAGES, provider_class=TextAnswer)
		self.assertEqual(answer["text"], "Fixture text.")
		self.assertEqual(answer["usage"], {"input": None, "output": None})

	def test_client_refuses_before_starting_the_provider(self):
		request = policy.Request(MESSAGES, [], {"type": "object"}, 8)
		with self.assertRaises(providers.adapters.GatewayError) as failure:
			providers.ProviderClient(TextOnlyProvider).complete(
				SimpleNamespace(api="fixture-api"), "m", request
			)
		self.assertEqual(failure.exception.code, "unsupported_capability")
		self.assertFalse(failure.exception.may_be_billed)
		self.assertEqual(TextOnlyProvider.started, [])

	def test_result_type_rejects_a_malformed_response(self):
		for kwargs in ({"text": None}, {"input_tokens": -1}, {"output_tokens": "3"}, {"tool_calls": ("x",)}):
			values = {
				"api": "fixture-api",
				"model": "m",
				"text": "ok",
				"tool_calls": (),
				"input_tokens": 1,
				"output_tokens": 1,
				**kwargs,
			}
			with self.subTest(**kwargs), self.assertRaises(providers.adapters.GatewayError) as failure:
				providers.ModelResult(**values)
			self.assertEqual(failure.exception.code, "invalid_response")

	def test_built_in_adapters_use_the_http_provider(self):
		for adapter in ("openai", "anthropic", "gemini", "ollama"):
			self.assertIs(providers.for_adapter(adapter), providers.HttpProvider)
		self.assertTrue({"text", "tools", "json_schema"} <= providers.HttpProvider.capabilities)

	def test_default_route_sends_through_the_http_adapter(self):
		answer = {
			"api": "fixture-api",
			"model": "fixture-model-id",
			"text": "Fixture summary.",
			"tool_calls": [],
			"usage": {"input": 7, "output": 3},
		}
		with Sandbox("openai"), patch.object(providers.adapters, "complete", return_value=answer) as send:
			returned = gateway.complete("fixture-route", MESSAGES, tools=TOOLS)
		self.assertEqual(returned, answer)
		send.assert_called_once()


if __name__ == "__main__":
	unittest.main()
