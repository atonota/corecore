# SPDX-License-Identifier: MIT
"""CC-145: the gateway picks a model by the input type the task needs.

Each case runs in its own sandbox. No request reaches a real provider.
The vision model and the text-only model are separate fixture targets.
"""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

from platform_core.model_gateway import adapters, gateway, ledger, policy, providers

PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAwS2OUAAAAABJRU5ErkJggg=="
IMAGE_MESSAGES = [
	{
		"role": "user",
		"content": [
			{"type": "text", "text": "Read the total on this receipt."},
			{"type": "image", "media_type": "image/png", "data": PIXEL},
		],
	}
]
TEXT_MESSAGES = [{"role": "user", "content": "Summarize the fixture note."}]


def _target(api, model, capabilities, priority):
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
			base_url="https://provider.invalid",
			auth_type="none",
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
			capabilities=capabilities,
			output_tokens_per_second=200,
		),
	)


def text_only_target():
	# The text-only model comes first, so a plain priority choice would pick it.
	return _target("text-api", "text-model", '["text"]', 0)


def vision_target():
	return _target("vision-api", "vision-model", '["text", "vision"]', 1)


class FixtureProvider(providers.ModelProvider):
	"""Records every request it receives and answers with a fixed sample response."""

	capabilities = frozenset({providers.TEXT, providers.VISION})
	sent: ClassVar[list] = []

	def send(self, model, request, **options):
		type(self).sent.append((self.endpoint.api, model, request))
		return {"text": "Total: 42 TL."}

	def to_result(self, model, raw):
		return providers.ModelResult(self.endpoint.api, model, raw["text"])


class Sandbox:
	"""Isolates one case: it replaces the site, the ledger and the network boundary."""

	def __init__(self, *targets):
		self.targets = {target.api.name: target for target in targets}
		self.stack = ExitStack()

	def __enter__(self):
		targets = self.targets
		patches = [
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(None, list(targets.values()))),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_target", side_effect=lambda api, _model: targets[api]),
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


class ModelByInputTypeTests(unittest.TestCase):
	def setUp(self):
		FixtureProvider.sent = []

	def test_cc_145_a_image_goes_to_the_vision_model(self):
		with Sandbox(text_only_target(), vision_target()) as sandbox:
			answer = gateway.complete("fixture-route", IMAGE_MESSAGES, provider_class=FixtureProvider)
		self.assertEqual(answer["api"], "vision-api")
		self.assertEqual(answer["model"], "vision-model-id")
		self.assertEqual(len(FixtureProvider.sent), 1)
		api, model, request = FixtureProvider.sent[0]
		self.assertEqual((api, model), ("vision-api", "vision-model-id"))
		self.assertEqual(request.messages[0]["content"][1]["data"], PIXEL)
		self.assertEqual(sandbox.reserve.call_count, 1)
		self.assertEqual(sandbox.reserve.call_args.args[1].api.name, "vision-api")

	def test_cc_145_b_text_only_model_never_receives_an_image(self):
		with Sandbox(text_only_target()) as sandbox, self.assertRaises(policy.Denied) as failure:
			gateway.complete("fixture-route", IMAGE_MESSAGES, provider_class=FixtureProvider)
		self.assertEqual((failure.exception.status, failure.exception.code), (400, "unsupported_capability"))
		self.assertEqual(FixtureProvider.sent, [])
		sandbox.reserve.assert_not_called()

	def test_text_request_still_uses_the_first_model(self):
		with Sandbox(text_only_target(), vision_target()):
			answer = gateway.complete("fixture-route", TEXT_MESSAGES, provider_class=FixtureProvider)
		self.assertEqual(answer["api"], "text-api")

	def test_input_type_comes_from_the_request(self):
		image = policy.parse(IMAGE_MESSAGES, None, None, 8)
		text = policy.parse(TEXT_MESSAGES, None, None, 8)
		self.assertEqual(providers.input_capabilities(image), frozenset({providers.VISION}))
		self.assertEqual(providers.input_capabilities(text), frozenset())
		self.assertIn(providers.VISION, providers.required_capabilities(image))

	def test_parse_rejects_a_malformed_image(self):
		bad_parts = (
			{"type": "image", "media_type": "image/svg+xml", "data": PIXEL},
			{"type": "image", "media_type": "image/png", "data": "not base64!"},
			{"type": "image", "media_type": "image/png", "data": ""},
			{"type": "image", "media_type": "image/png", "data": PIXEL, "url": "https://x.invalid"},
			{"type": "audio", "data": PIXEL},
		)
		for part in bad_parts:
			with self.subTest(part=part), self.assertRaises(policy.Denied) as failure:
				policy.parse([{"role": "user", "content": [part]}], None, None, 8)
			self.assertEqual(failure.exception.code, "invalid_request")
		for role in ("system", "assistant"):
			message = {"role": role, "content": IMAGE_MESSAGES[0]["content"]}
			with self.subTest(role=role), self.assertRaises(policy.Denied):
				policy.parse([message], None, None, 8)

	def test_image_cannot_be_masked_so_it_never_leaves_for_an_external_provider(self):
		request = policy.parse(IMAGE_MESSAGES, None, None, 8)
		with self.assertRaises(policy.Denied) as failure:
			request.masked()
		self.assertEqual((failure.exception.status, failure.exception.code), (403, "data_policy_denied"))

	def test_masking_still_covers_text_parts(self):
		content = [{"type": "text", "text": "Read the total."}]
		with patch.object(policy, "mask_text", side_effect=lambda text: "masked:" + text):
			request = policy.parse([{"role": "user", "content": content}], None, None, 8).masked()
		self.assertEqual(request.messages[0]["content"], [{"type": "text", "text": "masked:Read the total."}])

	def test_http_adapters_put_the_image_in_their_own_format(self):
		self.assertIn(providers.VISION, providers.HttpProvider.capabilities)
		openai = adapters._payload("openai", "m", IMAGE_MESSAGES, 8, [], None)["messages"][0]["content"]
		self.assertEqual(
			openai[1], {"type": "image_url", "image_url": {"url": "data:image/png;base64," + PIXEL}}
		)
		anthropic = adapters._payload("anthropic", "m", IMAGE_MESSAGES, 8, [], None)["messages"][0]["content"]
		self.assertEqual(
			anthropic[1],
			{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PIXEL}},
		)
		gemini = adapters._payload("gemini", "m", IMAGE_MESSAGES, 8, [], None)["contents"][0]["parts"]
		self.assertEqual(gemini[1], {"inlineData": {"mimeType": "image/png", "data": PIXEL}})
		ollama = adapters._payload("ollama", "m", IMAGE_MESSAGES, 8, [], None)["messages"][0]
		self.assertEqual(
			ollama, {"role": "user", "content": "Read the total on this receipt.", "images": [PIXEL]}
		)
		# A plain text message keeps its old shape.
		plain = adapters._payload("openai", "m", TEXT_MESSAGES, 8, [], None)["messages"]
		self.assertEqual(plain, TEXT_MESSAGES)


if __name__ == "__main__":
	unittest.main()
