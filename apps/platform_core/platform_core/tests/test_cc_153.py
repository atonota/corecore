# SPDX-License-Identifier: MIT
"""CC-153: the site's own required model connection takes every model request.

The tests call gateway.complete, the entry that every model task uses.
Each case builds its own sandbox, so the local provider case and the outage case stay apart.
No request reaches a real provider. A fixture provider returns a sample answer.
"""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

import frappe

from platform_core.model_gateway import adapters, gateway, ledger, policy, providers

LOCAL_URL = "http://llm.kurum.internal:11434"
CLOUD_URL = "https://cloud.provider.invalid"
MESSAGES = [{"role": "user", "content": "Summarize the fixture note."}]


def _rows():
	"""Database rows of two connections: the site's local one and a public cloud one."""
	return {
		"PLT AI API": [
			SimpleNamespace(
				name="cloud-api",
				account="cloud-account",
				allowed_models="[]",
				enabled=1,
				health_status="healthy",
				priority=0,
				weight=1,
				modified="fixture",
				base_url=CLOUD_URL,
				auth_type="none",
				oauth_client_id="",
			),
			SimpleNamespace(
				name="local-api",
				account="local-account",
				allowed_models="[]",
				enabled=1,
				health_status="healthy",
				priority=9,
				weight=1,
				modified="fixture",
				base_url=LOCAL_URL,
				auth_type="none",
				oauth_client_id="",
			),
		],
		"PLT AI Account": [
			SimpleNamespace(
				name="cloud-account", provider="cloud", enabled=1, has_monthly_budget=0, currency="USD"
			),
			SimpleNamespace(
				name="local-account", provider="local", enabled=1, has_monthly_budget=0, currency="USD"
			),
		],
		"PLT AI Provider": [
			SimpleNamespace(name="cloud", enabled=1, adapter="openai", default_url=""),
			SimpleNamespace(name="local", enabled=1, adapter="ollama", default_url=""),
		],
		"PLT AI Model": [
			SimpleNamespace(
				name=name,
				provider=provider,
				model_id=name + "-id",
				enabled=1,
				context_size=128,
				prices_known=0,
				input_price=0,
				output_price=0,
				cost_currency="USD",
				capabilities='["text"]',
				output_tokens_per_second=200,
			)
			for name, provider in (("cloud-model", "cloud"), ("local-model", "local"))
		],
	}


class FixtureProvider(providers.ModelProvider):
	"""Records each request and answers with a sample response. It never opens a socket."""

	capabilities = frozenset({providers.TEXT})
	sent: ClassVar[list] = []
	failure: ClassVar[str | None] = None

	def send(self, model, request, **options):
		type(self).sent.append((self.endpoint.api, self.endpoint.kind, model, request))
		if type(self).failure:
			raise adapters.GatewayError(type(self).failure)
		return {"text": "Sample answer."}

	def to_result(self, model, raw):
		return providers.ModelResult(self.endpoint.api, model, raw["text"])


class Sandbox:
	"""One isolated site: its settings, its records, its ledger and its network boundary."""

	def __init__(self, settings):
		self.settings = settings
		self.rows = _rows()
		self.stack = ExitStack()

	def _get_all(self, doctype, filters, fields, limit):
		names = set(filters["name"][1])
		return [row for row in self.rows[doctype] if row.name in names][:limit]

	def _get_doc(self, doctype, name):
		for row in self.rows[doctype]:
			if row.name == name:
				return row
		raise frappe.DoesNotExistError

	def __enter__(self):
		# The route itself names only the public cloud connection.
		route = SimpleNamespace(
			name="fixture-route",
			enabled=1,
			required_role="",
			data_policy="masked",
			selection_mode="priority",
			required_capabilities="[]",
			targets=[SimpleNamespace(api="cloud-api", model="cloud-model")],
		)
		self.db = Mock(get_singles_dict=Mock(return_value=dict(self.settings)))
		conf = {
			"model_gateway_endpoints": {
				LOCAL_URL: {"kind": "local", "addresses": ["10.0.0.5"]},
				CLOUD_URL: "external",
			}
		}
		patches = [
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway.policy, "require_route"),
			patch.object(gateway.frappe, "db", self.db),
			patch.object(gateway.frappe, "conf", conf),
			patch.object(gateway.frappe, "cache", Mock(get=Mock(return_value=None))),
			patch.object(gateway.frappe, "get_all", side_effect=self._get_all),
			patch.object(
				gateway.frappe,
				"get_doc",
				side_effect=lambda doctype, name: route
				if doctype == "PLT AI Route"
				else self._get_doc(doctype, name),
			),
			patch.object(ledger, "is_pending", return_value=True),
			patch.object(ledger, "finish"),
		]
		for replacement in patches:
			self.stack.enter_context(replacement)
		self.reserve = self.stack.enter_context(patch.object(gateway, "_reserve", return_value="fixture-log"))
		return self

	def __exit__(self, *exc):
		return self.stack.__exit__(*exc)


REQUIRED = {"required_api": "local-api", "required_model": "local-model"}


class RequiredConnectionTests(unittest.TestCase):
	def setUp(self):
		FixtureProvider.sent = []
		FixtureProvider.failure = None

	def test_cc_153_a_every_request_goes_to_the_local_provider(self):
		with Sandbox(REQUIRED) as sandbox:
			answer = gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
			chunk = gateway.complete(
				"fixture-route",
				MESSAGES,
				limit=64,
				tag=gateway.ChunkTag("job", 0),
				provider_class=FixtureProvider,
			)
		self.assertEqual((answer["api"], answer["model"]), ("local-api", "local-model-id"))
		self.assertEqual(chunk["api"], "local-api")
		self.assertEqual(
			[(api, kind, model) for api, kind, model, _request in FixtureProvider.sent],
			[("local-api", "local", "local-model-id")] * 2,
		)
		# A local connection keeps the data inside the site, so the text is not masked.
		self.assertEqual(FixtureProvider.sent[0][3].messages, MESSAGES)
		self.assertEqual({call.args[1].api.name for call in sandbox.reserve.call_args_list}, {"local-api"})
		sandbox.db.get_singles_dict.assert_called_with("PLT AI Settings")

	def test_cc_153_b_local_outage_never_falls_back_to_the_cloud(self):
		FixtureProvider.failure = "connect_failed"
		with Sandbox(REQUIRED) as sandbox, self.assertRaises(policy.Denied) as failure:
			gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
		self.assertEqual((failure.exception.status, failure.exception.code), (503, "provider_unavailable"))
		self.assertEqual([entry[0] for entry in FixtureProvider.sent], ["local-api"])
		self.assertEqual({call.args[1].api.name for call in sandbox.reserve.call_args_list}, {"local-api"})

	def test_without_a_required_connection_the_route_is_used(self):
		with Sandbox({}):
			answer = gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
		self.assertEqual(answer["api"], "cloud-api")
		self.assertEqual(FixtureProvider.sent[0][1], "external")

	def test_missing_or_disabled_required_connection_sends_nothing(self):
		cases = {
			"half setting": {"required_api": "local-api"},
			"deleted connection": {"required_api": "gone-api", "required_model": "local-model"},
			"disabled connection": REQUIRED,
		}
		for label, settings in cases.items():
			with self.subTest(label), Sandbox(settings) as sandbox:
				sandbox.rows["PLT AI API"][1].enabled = 0
				with self.assertRaises(policy.Denied) as failure:
					gateway.complete("fixture-route", MESSAGES, provider_class=FixtureProvider)
				self.assertEqual(failure.exception.code, "provider_unavailable")
				sandbox.reserve.assert_not_called()
		self.assertEqual(FixtureProvider.sent, [])

	def test_manager_cannot_test_another_connection(self):
		with (
			Sandbox(REQUIRED),
			patch.object(gateway, "_dispatch") as dispatch,
			self.assertRaises(frappe.PermissionError),
		):
			gateway.test_api("cloud-api", "cloud-model")
		dispatch.assert_not_called()


if __name__ == "__main__":
	unittest.main()
