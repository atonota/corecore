# SPDX-License-Identifier: MIT
"""CC-P321: the gateway routes a speech request by its language and region.

Each case runs in its own sandbox. No request reaches a real provider.
A fake speech provider stands in for the external service.
"""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

from platform_core.model_gateway import api, gateway, ledger, policy, providers, routing

# A short fixture sound. It is not real speech.
SOUND = "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA="
SPEECH_MESSAGES = [
	{
		"role": "user",
		"content": [
			{"type": "text", "text": "Transcribe the recording."},
			{"type": "audio", "media_type": "audio/wav", "data": SOUND},
		],
	}
]


def _target(api_name, model, *, priority, locales):
	return gateway.Target(
		SimpleNamespace(
			name=api_name,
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
			capabilities='["text", "audio_input", "audio_output"]',
			speech_locales=locales,
			output_tokens_per_second=200,
		),
	)


def german_target():
	# This model comes first, so a plain priority choice would pick it.
	return _target("german-api", "german-model", priority=0, locales='["de-DE"]')


def swiss_target():
	return _target("swiss-api", "swiss-model", priority=1, locales='["de-CH", "fr-CH"]')


def arabic_target():
	return _target("arabic-api", "arabic-model", priority=2, locales='["ar-SA"]')


class FakeSpeechProvider(providers.ModelProvider):
	"""A fake speech provider. It records each request and answers with fixed data."""

	capabilities = frozenset({providers.TEXT, providers.AUDIO_INPUT, providers.AUDIO_OUTPUT})
	sent: ClassVar[list] = []

	def send(self, model, request, **options):
		type(self).sent.append((self.endpoint.api, model, request))
		return {"text": "Grüezi.", "audio": {"media_type": "audio/wav", "data": SOUND}}

	def to_result(self, model, raw):
		return providers.ModelResult(self.endpoint.api, model, raw["text"], audio=raw["audio"])


class Sandbox:
	"""Isolates one case: it replaces the site, the ledger and the network boundary."""

	def __init__(self, *targets):
		self.targets = {target.api.name: target for target in targets}
		self.stack = ExitStack()

	def __enter__(self):
		targets = self.targets
		patches = [
			# Each case brings its own empty site settings. Other test files may clear them.
			patch.object(gateway.frappe.local, "conf", gateway.frappe._dict(), create=True),
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(None, list(targets.values()))),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway, "_target", side_effect=lambda name, _model: targets[name]),
			patch.object(gateway.frappe, "cache", Mock(get=Mock(return_value=None))),
			patch.object(gateway.policy, "outbound", side_effect=lambda _b, _o, _r, request: request),
			patch.object(gateway.Target, "endpoint", lambda self: SimpleNamespace(api=self.api.name)),
			patch.object(gateway.residency, "RegionPolicy", lambda: _AllRegions()),
			patch.object(gateway.spending_limit, "for_current_site", lambda: _NoLimit()),
			patch.object(ledger, "is_pending", return_value=True),
			patch.object(ledger, "finish"),
		]
		for replacement in patches:
			self.stack.enter_context(replacement)
		self.reserve = self.stack.enter_context(patch.object(gateway, "_reserve", return_value="fixture-log"))
		return self

	def __exit__(self, *exc):
		return self.stack.__exit__(*exc)


class _AllRegions:
	def allowed(self):
		return None

	def restrict(self, targets):
		return list(targets)

	def permits(self, _url, _allowed):
		return True


class _NoLimit:
	def applies(self):
		return False


class SpeechLocaleRoutingTests(unittest.TestCase):
	def setUp(self):
		FakeSpeechProvider.sent = []

	def test_cc_p321_a_de_ch_speech_goes_to_the_only_swiss_model(self):
		with Sandbox(german_target(), swiss_target(), arabic_target()) as sandbox:
			answer = gateway.complete(
				"fixture-route",
				SPEECH_MESSAGES,
				speech_locale="de-CH",
				audio_output=True,
				provider_class=FakeSpeechProvider,
			)
		self.assertEqual((answer["api"], answer["model"]), ("swiss-api", "swiss-model-id"))
		self.assertEqual(answer["audio"], {"media_type": "audio/wav", "data": SOUND})
		self.assertEqual(len(FakeSpeechProvider.sent), 1)
		_api, _model, request = FakeSpeechProvider.sent[0]
		self.assertEqual(request.speech_locale, "de-CH")
		self.assertTrue(request.audio_output)
		self.assertEqual(request.messages[0]["content"][1]["data"], SOUND)
		self.assertEqual(sandbox.reserve.call_count, 1)
		self.assertEqual(sandbox.reserve.call_args.args[1].api.name, "swiss-api")

	def test_cc_p321_b_no_model_for_the_region_stops_with_unsupported_capability(self):
		with (
			Sandbox(german_target(), arabic_target()) as sandbox,
			self.assertRaises(policy.Denied) as failure,
		):
			gateway.complete(
				"fixture-route",
				SPEECH_MESSAGES,
				speech_locale="de-CH",
				provider_class=FakeSpeechProvider,
			)
		self.assertEqual((failure.exception.status, failure.exception.code), (400, "unsupported_capability"))
		self.assertEqual(FakeSpeechProvider.sent, [])
		sandbox.reserve.assert_not_called()

	def test_public_interface_carries_the_speech_locale(self):
		# The public interface takes no provider class, so the adapter lookup returns the fake.
		with (
			Sandbox(german_target(), swiss_target(), arabic_target()),
			patch.object(providers, "for_adapter", return_value=FakeSpeechProvider),
		):
			answer = api.complete("fixture-route", SPEECH_MESSAGES, speech_locale="ar-SA", audio_output=True)
		self.assertEqual(answer["api"], "arabic-api")

	def test_locale_is_matched_by_canonical_spelling(self):
		request = policy.parse(SPEECH_MESSAGES, None, None, 8, speech_locale="de-ch")
		self.assertEqual(request.speech_locale, "de-CH")
		with Sandbox(german_target(), swiss_target()):
			answer = gateway.complete(
				"fixture-route", SPEECH_MESSAGES, speech_locale="DE-ch", provider_class=FakeSpeechProvider
			)
		self.assertEqual(answer["api"], "swiss-api")

	def test_speech_locale_needs_a_language_and_a_region(self):
		with Sandbox(swiss_target()) as sandbox, self.assertRaises(policy.Denied) as failure:
			gateway.complete(
				"fixture-route", SPEECH_MESSAGES, speech_locale="de", provider_class=FakeSpeechProvider
			)
		self.assertEqual((failure.exception.status, failure.exception.code), (400, "invalid_request"))
		sandbox.reserve.assert_not_called()

	def test_another_region_of_the_same_language_does_not_match(self):
		with Sandbox(swiss_target()), self.assertRaises(policy.Denied) as failure:
			gateway.complete(
				"fixture-route", SPEECH_MESSAGES, speech_locale="de-AT", provider_class=FakeSpeechProvider
			)
		self.assertEqual(failure.exception.code, "unsupported_capability")

	def test_audio_without_audio_capability_stops(self):
		text_only = _target("text-api", "text-model", priority=0, locales='["de-CH"]')
		text_only.model.capabilities = '["text"]'
		with Sandbox(text_only) as sandbox, self.assertRaises(policy.Denied) as failure:
			gateway.complete("fixture-route", SPEECH_MESSAGES, provider_class=FakeSpeechProvider)
		self.assertEqual((failure.exception.status, failure.exception.code), (400, "unsupported_capability"))
		sandbox.reserve.assert_not_called()

	def test_http_provider_does_not_claim_speech(self):
		# The built-in HTTP adapters have no audio format, so they never receive audio.
		self.assertNotIn(providers.AUDIO_INPUT, providers.HttpProvider.capabilities)
		self.assertNotIn(providers.AUDIO_OUTPUT, providers.HttpProvider.capabilities)
		swiss = swiss_target()
		with Sandbox(swiss) as sandbox, self.assertRaises(policy.Denied) as failure:
			gateway.complete("fixture-route", SPEECH_MESSAGES, speech_locale="de-CH")
		self.assertEqual(failure.exception.code, "unsupported_capability")
		sandbox.reserve.assert_not_called()

	def test_capabilities_come_from_the_request(self):
		speech = policy.parse(SPEECH_MESSAGES, None, None, 8, speech_locale="ar-SA", audio_output=True)
		self.assertEqual(
			providers.input_capabilities(speech),
			frozenset({providers.AUDIO_INPUT, providers.AUDIO_OUTPUT}),
		)
		spoken_reply = policy.parse(
			[{"role": "user", "content": "Say hello."}],
			None,
			None,
			8,
			speech_locale="ar-SA",
			audio_output=True,
		)
		self.assertEqual(providers.input_capabilities(spoken_reply), frozenset({providers.AUDIO_OUTPUT}))

	def test_parse_rejects_bad_speech_input(self):
		cases = (
			({"speech_locale": "de_CH"}, SPEECH_MESSAGES),
			({"speech_locale": "german"}, SPEECH_MESSAGES),
			({"speech_locale": ""}, SPEECH_MESSAGES),
			({"speech_locale": 7}, SPEECH_MESSAGES),
			({"audio_output": "yes"}, SPEECH_MESSAGES),
			# A locale without any audio has nothing to describe.
			({"speech_locale": "de-CH"}, [{"role": "user", "content": "Hello."}]),
			(
				{},
				[
					{
						"role": "user",
						"content": [{"type": "audio", "media_type": "audio/x-midi", "data": SOUND}],
					}
				],
			),
			(
				{},
				[{"role": "user", "content": [{"type": "audio", "media_type": "audio/wav", "data": "bad!"}]}],
			),
			({}, [{"role": "assistant", "content": SPEECH_MESSAGES[0]["content"]}]),
		)
		for options, messages in cases:
			with (
				self.subTest(options=options, messages=messages),
				self.assertRaises(policy.Denied) as failure,
			):
				policy.parse(messages, None, None, 8, **options)
			self.assertEqual(failure.exception.code, "invalid_request")

	def test_audio_cannot_be_masked_so_it_never_leaves_for_an_external_provider(self):
		request = policy.parse(SPEECH_MESSAGES, None, None, 8, speech_locale="de-CH")
		with self.assertRaises(policy.Denied) as failure:
			request.masked()
		self.assertEqual((failure.exception.status, failure.exception.code), (403, "data_policy_denied"))
		reply = policy.parse(
			[{"role": "user", "content": "Say hello."}],
			None,
			None,
			8,
			speech_locale="de-CH",
			audio_output=True,
		).masked()
		self.assertEqual((reply.speech_locale, reply.audio_output), ("de-CH", True))

	def test_route_filter_keeps_only_models_of_the_locale(self):
		entries = [
			routing.Candidate("a", "m1", priority=0, speech_locales=frozenset({"de-DE"})),
			routing.Candidate("b", "m2", priority=1, speech_locales=frozenset({"de-CH"})),
		]
		chosen = routing.candidates(entries, now=0, locale="de-CH")
		self.assertEqual([entry.api for entry in chosen], ["b"])
		self.assertEqual(len(routing.candidates(entries, now=0)), 2)

	def test_model_validates_speech_locales(self):
		from platform_core.model_gateway.doctype import validation
		from platform_core.model_gateway.doctype.validation import encode_locales

		self.assertEqual(
			encode_locales('["de-ch", "ar-SA"]', "Speech Locales", "PLT AI Model"), '["de-CH","ar-SA"]'
		)
		for bad in ('["de_CH"]', '["de-CH", "de-ch"]', '[""]', "{}"):
			with (
				self.subTest(bad=bad),
				patch.object(validation, "_", side_effect=lambda text, **context: text),
				patch.object(validation.frappe, "throw", side_effect=ValueError),
				self.assertRaises(ValueError),
			):
				encode_locales(bad, "Speech Locales", "PLT AI Model")


if __name__ == "__main__":
	unittest.main()
