# SPDX-License-Identifier: MIT
"""CC-144: a company's model key stays inside that company.

Each company has its own Frappe site. The gateway resolves the connection on
the current site and carries only a reference to the secret. The key is read
at send time, and only when the reference belongs to the current site.

Each case runs in its own sandbox. No request reaches a real provider. The
sandbox answers with a fixed sample response.
"""

import dataclasses
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from platform_core.model_gateway import adapters, credentials, gateway, ledger, policy, providers

SITE_A = "a.cc-144.invalid"
SITE_B = "b.cc-144.invalid"
API_A = "cc144-connection-a"
API_B = "cc144-connection-b"
KEY_A = "fixture-key-company-a"
KEY_B = "fixture-key-company-b"
MESSAGES = [{"role": "user", "content": "Summarize the fixture note."}]
SAMPLE_RESPONSE = {
	"choices": [{"message": {"content": "Fixture answer."}}],
	"usage": {"prompt_tokens": 5, "completion_tokens": 2},
}


def _target(api_name):
	return gateway.Target(
		SimpleNamespace(
			name=api_name,
			account="cc144-account",
			allowed_models="[]",
			enabled=1,
			health_status="healthy",
			priority=0,
			weight=1,
			modified="fixture",
			base_url="https://provider.cc-144.invalid",
			auth_type="api_key",
			oauth_client_id="",
		),
		SimpleNamespace(
			name="cc144-account",
			enabled=1,
			has_monthly_budget=0,
			currency="USD",
			organization_id="",
			project_id="",
		),
		SimpleNamespace(name="cc144-provider", enabled=1, adapter="openai", default_url=""),
		SimpleNamespace(
			name="cc144-model",
			provider="cc144-provider",
			model_id="fixture-model-id",
			enabled=1,
			context_size=128,
			prices_known=0,
			cost_currency="USD",
			capabilities="[]",
			output_tokens_per_second=200,
		),
	)


class CompanySandbox:
	"""Two companies, each with its own site and its own password store."""

	def __init__(self, site, api_name):
		self.site = site
		self.target = _target(api_name)
		self.stores = {SITE_A: {API_A: KEY_A}, SITE_B: {API_B: KEY_B}}
		self.reads = []
		self.sent = []
		self.endpoints = []
		self.stack = ExitStack()

	def _decrypt(self, doctype, name, fieldname="password", raise_exception=True):
		# Frappe reads the password table of the current site only.
		site = frappe.local.site
		self.reads.append((site, doctype, name, fieldname))
		return self.stores.get(site, {}).get(name) if doctype == "PLT AI API" else None

	def _post(self, session, url, **kwargs):
		self.sent.append(dict(kwargs.get("headers") or {}))
		return 200, SAMPLE_RESPONSE

	def use_site(self, site):
		frappe.local.site = site

	def __enter__(self):
		self.previous = getattr(frappe.local, "site", None)
		self.use_site(self.site)
		original_complete = providers.ProviderClient.complete

		def spy(client, endpoint, model, request, **options):
			self.endpoints.append(endpoint)
			return original_complete(client, endpoint, model, request, **options)

		target = self.target
		for replacement in (
			patch.object(gateway.policy, "require_user"),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(None, [target])),
			patch.object(gateway, "_target", return_value=target),
			patch.object(gateway, "_set_health"),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.object(gateway.frappe, "cache", Mock(get=Mock(return_value=None))),
			patch.object(gateway.policy, "outbound", side_effect=lambda _b, _o, _r, request: request),
			patch.object(gateway.policy, "connection_policy", return_value=("external", (), ())),
			patch.object(ledger, "is_pending", return_value=True),
			patch.object(ledger, "finish"),
			patch.object(gateway, "_reserve", return_value="cc144-log"),
			patch.object(credentials, "get_decrypted_password", side_effect=self._decrypt),
			patch.object(adapters, "_post_json", side_effect=self._post),
			patch.object(providers.ProviderClient, "complete", spy),
		):
			self.stack.enter_context(replacement)
		return self

	def __exit__(self, *exc):
		try:
			return self.stack.__exit__(*exc)
		finally:
			frappe.local.site = self.previous


def _plain_values(endpoint):
	return [part for part in dataclasses.astuple(endpoint) if isinstance(part, str)]


class CompanyKeyIsolationTests(unittest.TestCase):
	def test_cc_144_a_company_a_uses_only_its_own_connection(self):
		with CompanySandbox(SITE_A, API_A) as sandbox:
			answer = gateway.complete("cc144-route", MESSAGES)

		self.assertEqual(answer["text"], "Fixture answer.")
		self.assertEqual(answer["api"], API_A)
		# The provider request carries company A's key and nothing else.
		self.assertEqual(sandbox.sent, [{"Authorization": f"Bearer {KEY_A}"}])
		# The gateway handed the provider only a reference to the secret.
		(endpoint,) = sandbox.endpoints
		self.assertEqual(endpoint.secret, credentials.SecretRef(SITE_A, API_A))
		self.assertNotIn(KEY_A, _plain_values(endpoint))
		self.assertNotIn(KEY_A, repr(endpoint))
		# Only company A's connection was read, on company A's site.
		self.assertEqual(sandbox.reads, [(SITE_A, "PLT AI API", API_A, "api_key")])

	def test_cc_144_b_company_b_connection_number_reads_no_other_key(self):
		# Company B's connection resolves to a reference bound to site B.
		with CompanySandbox(SITE_B, API_B) as sandbox:
			endpoint_b = sandbox.target.endpoint()
			self.assertEqual(endpoint_b.secret, credentials.SecretRef(SITE_B, API_B))
			self.assertNotIn(KEY_B, _plain_values(endpoint_b))
			self.assertEqual(sandbox.reads, [])

			# The same reference reaches a request that runs for company A.
			sandbox.use_site(SITE_A)
			request = policy.Request(MESSAGES, [], None, 8)
			with self.assertRaises(adapters.GatewayError) as failure:
				providers.ProviderClient(providers.HttpProvider).complete(
					endpoint_b, "fixture-model-id", request
				)
			self.assertEqual(failure.exception.code, "configuration")
			self.assertFalse(failure.exception.may_be_billed)
			self.assertEqual(sandbox.reads, [])
			self.assertEqual(sandbox.sent, [])

		# Company A names company B's connection number on its own site.
		with CompanySandbox(SITE_A, API_B) as sandbox, self.assertRaises(policy.Denied):
			gateway.complete("cc144-route", MESSAGES)
		# Only site A was asked. Company B's key was never read or sent.
		self.assertEqual(sandbox.reads, [(SITE_A, "PLT AI API", API_B, "api_key")])
		self.assertEqual(sandbox.sent, [])

	def test_reference_without_a_site_is_refused(self):
		with CompanySandbox(SITE_A, API_A) as sandbox:
			with self.assertRaises(adapters.GatewayError):
				credentials.SecretRef("", API_A).reveal()
			sandbox.use_site(None)
			with self.assertRaises(adapters.GatewayError):
				credentials.SecretRef(SITE_A, API_A).reveal()
		self.assertEqual(sandbox.reads, [])

	def test_unresolved_reference_never_goes_into_a_request(self):
		with CompanySandbox(SITE_A, API_A) as sandbox:
			endpoint = sandbox.target.endpoint()
			with self.assertRaises(adapters.GatewayError) as failure:
				adapters.complete(endpoint, "fixture-model-id", MESSAGES, 8)
		self.assertEqual(failure.exception.code, "configuration")
		self.assertFalse(failure.exception.may_be_billed)
		self.assertEqual(sandbox.sent, [])
		self.assertEqual(sandbox.reads, [])

	def test_connection_without_authentication_carries_no_reference(self):
		target = _target(API_A)
		target.api.auth_type = "none"
		with CompanySandbox(SITE_A, API_A) as sandbox:
			endpoint = target.endpoint()
		self.assertEqual(endpoint.secret, "")
		self.assertEqual(sandbox.reads, [])


if __name__ == "__main__":
	unittest.main()
