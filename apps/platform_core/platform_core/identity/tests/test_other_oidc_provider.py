# SPDX-License-Identifier: MIT
"""idpass is the default sign-in provider and another standard OIDC provider also works (decision 0028).

Expected behaviour comes from docs/decisions/0028 and 0046:
- without `identity_oidc_issuer` the sign-in goes to the idpass realm,
- with it the sign-in uses only what OpenID Connect Discovery publishes for that issuer,
- an unknown or broken provider answer opens no session,
- the idpass services (service tokens, phone, MCP, identity-sync) answer "no service", never access.
Only the provider itself is faked: `requests.get` (discovery) and `requests.post` (token endpoint).
"""

import time
from typing import ClassVar
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import frappe
import requests
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity import (
	keycloak_session,
	mcp_tokens,
	oidc_endpoints,
	service_client,
	sign_in,
	site_settings,
)
from platform_core.identity.tests import helpers as h

ISSUER = "https://login.other-provider.test/tenant"
ATTACKER = "https://attacker.test"
OPAQUE_VALUE = "opaque"
DISCOVERY = {
	"issuer": ISSUER,
	"authorization_endpoint": "https://login.other-provider.test/tenant/authorize?p=signin",
	"token_endpoint": f"{ISSUER}/token",
	"jwks_uri": "https://keys.other-provider.test/tenant/keys",
	"end_session_endpoint": "https://login.other-provider.test/tenant/logout",
}
SETTINGS = {
	"identity_oidc_issuer": ISSUER,
	"identity_oidc_extra_hosts": ["keys.other-provider.test"],
	# Nothing of idpass is configured. Sign-in must still work (acceptance of decision 0028).
	"keycloak_public_url": "",
	"keycloak_client_id": "corecore-app",
	"identity_keycloak_only": 0,
}


class FakeResponse:
	def __init__(self, body, status_code: int = 200):
		self.status_code = status_code
		self._body = body
		self.content = body if isinstance(body, bytes) else frappe.as_json(body).encode()

	def __enter__(self):
		return self

	def __exit__(self, *_error):
		return None

	def iter_content(self, size):
		for start in range(0, len(self.content), size):
			yield self.content[start : start + size]

	def json(self):
		return self._body


class OtherProviderCase(FrappeAPITestCase):
	site_overrides = SETTINGS

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.settings = h.SiteSettings(cls.site_overrides).__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		h.ensure_user(h.AYSE)
		h.ensure_user(h.MEHMET)
		h.refresh()
		cls.patcher = h.jwks_patch()
		cls.patcher.start()
		cls.addClassCleanup(cls.patcher.stop)

	def setUp(self):
		super().setUp()
		self._clear()
		self.addCleanup(self._clear)
		oidc_endpoints.forget_cached()
		self.discovery = dict(DISCOVERY)
		self.gets: list[str] = []
		self.posts: list[dict] = []
		self.token_body: dict = {}
		for name, fake in (("get", self._get), ("post", self._post)):
			patcher = patch.object(requests, name, side_effect=fake)
			patcher.start()
			self.addCleanup(patcher.stop)
		self.client = h.new_client()

	def _clear(self):
		frappe.db.delete("PLT Identity Link", {"issuer": ISSUER})
		h.clear_links()
		frappe.cache.delete_keys("kimlik_activity")

	def _get(self, url, **kwargs):
		self.gets.append(url)
		self.assertFalse(kwargs.get("allow_redirects", True))
		return FakeResponse(self.discovery)

	def _post(self, url, **kwargs):
		self.posts.append({"url": url, **kwargs})
		return FakeResponse(self.token_body)

	def start(self, **params):
		return h.request(self.client.get, "/api/method/sign_in.start", query_string=params)

	def query(self, location: str) -> dict:
		return {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}

	def finish(self, query: dict, claims: dict | None = None, **overrides):
		values = {"iss": ISSUER, "aud": "corecore-app", "azp": None, "typ": None, **overrides}
		self.token_body = {
			"id_token": h.id_token(query, claims or h.userinfo("other-ayse", h.AYSE), **values),
			"access_token": OPAQUE_VALUE,
		}
		return h.request(
			self.client.get, h.CALLBACK, query_string={"code": "test-code", "state": query["state"]}
		)

	def sign_in(self, **overrides):
		"""A first sign-in of an idle user always restarts once with a fresh authentication (O-25)."""
		response = self.finish(self.query(self.start().headers["Location"]), **overrides)
		location = response.headers.get("Location", "")
		if response.status_code == 302 and location.startswith(DISCOVERY["authorization_endpoint"]):
			response = self.finish(self.query(location), **overrides)
		return response


class TestOtherProviderSignIn(OtherProviderCase):
	def test_start_uses_the_discovered_address_and_standard_scopes(self):
		location = self.start().headers["Location"]
		self.assertTrue(location.startswith(DISCOVERY["authorization_endpoint"] + "&"))
		query = self.query(location)
		self.assertEqual(self.gets, [ISSUER + "/.well-known/openid-configuration"])
		self.assertEqual(query["p"], "signin")
		self.assertEqual(query["client_id"], "corecore-app")
		self.assertEqual(set(query["scope"].split()), {"openid", "email", "profile"})
		self.assertEqual(query["code_challenge_method"], "S256")

	def test_the_social_login_record_holds_the_addresses_of_the_provider(self):
		from platform_core.identity import provider_setup

		provider_setup.ensure_social_login_key()
		record = frappe.get_doc("Social Login Key", "keycloak")
		self.assertEqual(record.base_url, ISSUER)
		self.assertEqual(record.authorize_url, DISCOVERY["authorization_endpoint"])
		self.assertEqual(record.access_token_url, DISCOVERY["token_endpoint"])
		self.assertEqual(record.api_endpoint, ISSUER)
		self.assertEqual(record.enable_social_login, 0)

	def test_a_person_of_the_site_signs_in(self):
		response = self.sign_in()
		self.assertEqual(response.status_code, 302, response.data[:300])
		self.assertEqual(h.logged_user(self.client), h.AYSE)
		self.assertEqual({call["url"] for call in self.posts}, {DISCOVERY["token_endpoint"]})
		self.assertTrue(frappe.db.exists("PLT Identity Link", {"issuer": ISSUER, "user": h.AYSE}))

	def test_fresh_attempt_asks_the_provider_for_auth_time(self):
		# OpenID Connect Core 2: `auth_time` is only guaranteed when `max_age` is requested.
		query = self.query(self.start(prompt="login").headers["Location"])
		self.assertEqual((query["prompt"], query["max_age"]), ("login", "0"))

	def test_forced_attempt_without_auth_time_opens_no_session(self):
		query = self.query(self.start(prompt="login").headers["Location"])
		self.assertEqual(self.finish(query, auth_time=None).status_code, 403)
		self.assertEqual(h.logged_user(self.client), "Guest")

	def test_wrong_issuer_unverified_email_and_unknown_person_are_refused(self):
		query = self.query(self.start().headers["Location"])
		self.assertEqual(self.finish(query, iss=h.ISSUER).status_code, 400)
		query = self.query(self.start().headers["Location"])
		unverified = h.userinfo("other-ayse", h.AYSE, email_verified=False)
		self.assertEqual(self.finish(query, unverified).status_code, 403)
		query = self.query(self.start().headers["Location"])
		stranger = h.userinfo("stranger", "stranger@example.test")
		self.assertEqual(self.finish(query, stranger).status_code, 403)
		self.assertEqual(h.logged_user(self.client), "Guest")

	def test_site_administrator_still_needs_the_admin_level(self):
		with patch.object(sign_in, "is_admin", return_value=True):
			self.assertEqual(self.sign_in().status_code, 403)
			self.assertEqual(h.logged_user(self.client), "Guest")
			self.assertEqual(self.sign_in(acr="admin").status_code, 302)
		self.assertEqual(h.logged_user(self.client), h.AYSE)

	def test_broken_discovery_opens_nothing(self):
		broken = (
			{**DISCOVERY, "issuer": "https://attacker.test"},
			{**DISCOVERY, "token_endpoint": f"{ISSUER}/token".replace("https:", "http:")},
			{**DISCOVERY, "token_endpoint": f"{ATTACKER}/token"},
			{**DISCOVERY, "jwks_uri": "https://attacker.test/keys"},
			{key: DISCOVERY[key] for key in DISCOVERY if key != "authorization_endpoint"},
			[],
		)
		for body in broken:
			with self.subTest(body=body):
				oidc_endpoints.forget_cached()
				self.discovery = body
				self.assertEqual(self.start().status_code, 503)

	def test_logout_closes_the_session_even_when_discovery_is_down(self):
		self.sign_in()
		oidc_endpoints.forget_cached()
		self.discovery = []
		response = h.request(
			self.client.post,
			"/api/method/platform_core.api.auth.logout",
			headers=h.csrf_headers(self.client),
		)
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(h.logged_user(self.client), "Guest")

	def test_logout_uses_the_end_session_address_or_the_panel(self):
		settings = site_settings.get()
		url = oidc_endpoints.end_session_url(settings, settings.panel_url)
		self.assertTrue(url.startswith(DISCOVERY["end_session_endpoint"] + "?"))
		oidc_endpoints.forget_cached()
		del self.discovery["end_session_endpoint"]
		self.assertEqual(oidc_endpoints.end_session_url(settings, settings.panel_url), settings.panel_url)


class TestOtherProviderSession(OtherProviderCase):
	def test_session_ends_one_hour_after_sign_in(self):
		self.sign_in()
		now = int(time.time())
		session_state = {"keycloak_sub": "other-ayse", "keycloak_iss": ISSUER}
		limit = keycloak_session.OTHER_PROVIDER_SESSION_SECONDS
		self.assertEqual(limit, 3600)
		fresh, old = {"keycloak_checked_at": now - 60}, {"keycloak_checked_at": now - limit - 1}
		self.assertTrue(keycloak_session.ensure_active("sid-1", {**session_state, **fresh}))
		self.assertFalse(keycloak_session.ensure_active("sid-1", {**session_state, **old}))
		self.assertFalse(keycloak_session.ensure_active("sid-1", session_state))

	def test_session_of_the_former_provider_closes(self):
		session_state = {
			"keycloak_sub": "sub",
			"keycloak_iss": h.ISSUER,
			"keycloak_checked_at": int(time.time()),
		}
		self.assertFalse(keycloak_session.ensure_active("sid-2", session_state))


class TestIdpassServicesAreClosed(OtherProviderCase):
	"""A mixed configuration: the idpass address is still set next to another provider."""

	site_overrides: ClassVar = {
		**SETTINGS,
		"keycloak_public_url": "https://pass.idpass.test",
		"mcp_oauth_enabled": 1,
		"mcp_oauth_resource": "https://tenant1.test/api/method/platform_core.api.ai.mcp",
		"mcp_oauth_client_ids": ["mcp-external"],
		"mcp_oauth_introspection_secret": OPAQUE_VALUE,
	}

	def test_service_and_phone_tokens_are_refused(self):
		token = h.key().sign(h.access_payload(iss=ISSUER, aud="corecore-app"))
		for path in ("platform_core.api.identity.list_identities", "platform_core.api.mobile.v1_bootstrap"):
			with self.subTest(path=path):
				response = h.request(
					self.client.post,
					f"/api/method/{path}",
					headers={"Authorization": f"Bearer {token}"},
				)
				self.assertEqual(response.status_code, 401)

	def test_mcp_and_identity_sync_have_no_service(self):
		self.assertIsNone(mcp_tokens.mcp_oauth_config())
		with self.assertRaises(ValueError):
			service_client.identity_sync_bearer()


class TestProviderOnlySite(OtherProviderCase):
	"""rc and prod sites set `identity_keycloak_only`. Another provider writes no company membership."""

	site_overrides: ClassVar = {**SETTINGS, "identity_keycloak_only": 1, "keycloak_organization_id": ""}

	def test_an_account_of_the_site_signs_in_without_an_idpass_membership(self):
		self.assertEqual(self.sign_in().status_code, 302)
		self.assertEqual(h.logged_user(self.client), h.AYSE)

	def test_a_configured_company_is_still_enforced(self):
		with patch.dict(frappe.conf, {"keycloak_organization_id": "company-a"}):
			from platform_core.identity import site_membership

			self.assertFalse(site_membership.may_open_session(h.MEHMET))


class TestIdpassIsTheDefault(FrappeAPITestCase):
	def test_a_blank_provider_setting_keeps_the_idpass_rules(self):
		from platform_core.identity import site_membership

		overrides = {"identity_oidc_issuer": " ", "identity_keycloak_only": 1, "keycloak_organization_id": ""}
		with h.SiteSettings(overrides), patch.dict(frappe.local.conf, overrides):
			self.assertFalse(site_membership.other_provider())
			self.assertTrue(site_membership.company_missing())

	def test_an_endless_discovery_answer_is_cut(self):
		read = []

		class Endless(FakeResponse):
			def iter_content(self, size):
				while True:
					read.append(size)
					yield b"x" * size

		with patch.object(requests, "get", return_value=Endless({})):
			with self.assertRaises(oidc_endpoints.IdentityProviderUnavailable):
				oidc_endpoints._fetch(ISSUER)
		self.assertLessEqual(sum(read), oidc_endpoints.MAX_BYTES + 16 * 1024)

	def test_without_the_setting_sign_in_goes_to_idpass(self):
		with h.SiteSettings({"identity_oidc_issuer": ""}):
			started, query = h.start_login(h.new_client())
			self.assertEqual(started.status_code, 200)
			url = started.json["message"]["login_url"]
			self.assertTrue(url.startswith(h.ISSUER + "/protocol/openid-connect/auth?"))
			self.assertEqual(query["scope"], "openid")
			settings = site_settings.get()
			self.assertFalse(settings.other_provider)
			self.assertEqual(settings.issuer, h.ISSUER)
