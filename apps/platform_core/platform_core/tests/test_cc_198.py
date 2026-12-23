# SPDX-License-Identifier: MIT
"""CC-198: the sign-in callback takes the identity provider through an interface.

Expected behaviour comes from task CC-198:

- CC-198-A: a local sample provider returns a verified account. The site membership is resolved
  from the local identity link and the user account. An application session opens on this site.
- CC-198-B: the provider gives an unverified response. No application session opens.

Both run through the real callback address, like the other sign-in tests. Only the provider is a
local sample. Each case has its own user, subject and browser client, so the cases stay apart.
"""

import time
from unittest.mock import patch

import frappe
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity import identity_provider, provider_setup
from platform_core.identity.tests import helpers as h

VERIFIED_USER = "cc198.dogrulanmis@example.test"
UNVERIFIED_USER = "cc198.dogrulanmamis@example.test"
OTHER_COMPANY_USER = "cc198.baska.sirket@example.test"
OTHER_COMPANY_ISSUER = "http://identity.localhost:8660/realms/baska-sirket"


class LocalSampleProvider(identity_provider.IdentityProvider):
	"""Local stand-in for the configured identity provider. It never calls the network.

	`accounts` maps a code to the verified claims of one account. Any other code is an unverified
	response. `issuer` is the provider address the verified identity reports.
	"""

	def __init__(self, issuer: str, accounts: dict[str, dict]):
		self.issuer = issuer
		self.accounts = accounts
		self.calls: list[dict] = []

	def verify(self, code: str, attempt: dict) -> identity_provider.VerifiedIdentity:
		self.calls.append({"code": code, "nonce": attempt.get("nonce")})
		claims = self.accounts.get(code)
		if claims is None:
			raise identity_provider.IdentityNotVerifiedError(
				400, "The identity provider did not verify this response."
			)
		# A real provider reports when the person signed in. The sign-in counts as fresh.
		return identity_provider.VerifiedIdentity(
			issuer=self.issuer,
			subject=claims["sub"],
			claims={"auth_time": int(time.time()), **claims},
			tokens={},
		)


class TestCC198IdentityProviderInterface(FrappeAPITestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.settings = h.SiteSettings().__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		for email in (VERIFIED_USER, UNVERIFIED_USER, OTHER_COMPANY_USER):
			h.ensure_user(email)
		h.refresh()

	@classmethod
	def tearDownClass(cls):
		h.clear_links(VERIFIED_USER, UNVERIFIED_USER, OTHER_COMPANY_USER)
		super().tearDownClass()

	def setUp(self):
		super().setUp()
		h.clear_links(VERIFIED_USER, UNVERIFIED_USER, OTHER_COMPANY_USER)
		h.clear_sessions_of(VERIFIED_USER, UNVERIFIED_USER, OTHER_COMPANY_USER)
		self.client = h.new_client()

	def _sign_in(self, provider: LocalSampleProvider, code: str):
		started, query = h.start_login(self.client, "/panel")
		self.assertEqual(started.status_code, 200, started.data[:300])
		with patch("platform_core.identity.sign_in.identity_provider_for", return_value=provider) as factory:
			response = h.request(
				self.client.get, h.CALLBACK, query_string={"code": code, "state": query["state"]}
			)
		factory.assert_called_once()
		self.assertEqual(provider.calls, [{"code": code, "nonce": query["nonce"]}])
		return response

	def test_cc_198_a_verified_account_of_local_sample_provider_opens_session(self):
		provider = LocalSampleProvider(
			h.ISSUER,
			{
				"cc198-a-code": {
					"sub": "cc198-a-sub",
					"email": VERIFIED_USER,
					"email_verified": True,
				}
			},
		)
		response = self._sign_in(provider, "cc198-a-code")
		self.assertEqual(response.status_code, 302, response.data[:300])
		self.assertTrue(response.headers["Location"].endswith("/panel"))
		self.assertEqual(h.logged_user(self.client), VERIFIED_USER)
		# The membership comes from this site's own record: the link names this site's provider.
		h.refresh()
		self.assertEqual(
			frappe.db.get_value("PLT Identity Link", {"issuer": h.ISSUER, "subject": "cc198-a-sub"}, "user"),
			VERIFIED_USER,
		)
		self.assertEqual(h.session_count(VERIFIED_USER), 1)
		self.assertEqual(len(h.sessions_containing('"keycloak_sub":"cc198-a-sub"')), 1)
		self.assertEqual(h.session_count(UNVERIFIED_USER), 0)

	def test_cc_198_b_unverified_response_opens_no_session(self):
		provider = LocalSampleProvider(
			h.ISSUER,
			{
				"cc198-a-code": {
					"sub": "cc198-a-sub",
					"email": VERIFIED_USER,
					"email_verified": True,
				}
			},
		)
		response = self._sign_in(provider, "cc198-b-unverified-code")
		self.assertEqual(response.status_code, 400, response.data[:300])
		self.assertEqual(h.logged_user(self.client), "Guest")
		h.refresh()
		self.assertEqual(h.session_count(UNVERIFIED_USER), 0)
		self.assertEqual(h.session_count(VERIFIED_USER), 0)
		self.assertFalse(frappe.db.exists("PLT Identity Link", {"subject": "cc198-a-sub"}))

	def test_provider_that_returns_a_plain_answer_opens_no_session(self):
		class PlainAnswerProvider(LocalSampleProvider):
			def verify(self, code, attempt):
				super().verify(code, attempt)
				return {"sub": "cc198-plain-sub", "email": UNVERIFIED_USER, "email_verified": True}

		provider = PlainAnswerProvider(h.ISSUER, {"cc198-plain-code": {"sub": "cc198-plain-sub"}})
		response = self._sign_in(provider, "cc198-plain-code")
		self.assertEqual(response.status_code, 400, response.data[:300])
		self.assertEqual(h.logged_user(self.client), "Guest")
		self.assertEqual(h.session_count(UNVERIFIED_USER), 0)

	def test_identity_of_another_company_provider_opens_no_session(self):
		provider = LocalSampleProvider(
			OTHER_COMPANY_ISSUER,
			{
				"cc198-other-code": {
					"sub": "cc198-other-sub",
					"email": OTHER_COMPANY_USER,
					"email_verified": True,
				}
			},
		)
		response = self._sign_in(provider, "cc198-other-code")
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertEqual(h.logged_user(self.client), "Guest")
		h.refresh()
		self.assertEqual(h.session_count(OTHER_COMPANY_USER), 0)
		self.assertFalse(frappe.db.exists("PLT Identity Link", {"subject": "cc198-other-sub"}))


class TestVerifiedIdentity(FrappeAPITestCase):
	def test_foreign_issuer_is_refused(self):
		with self.assertRaises(identity_provider.IdentityNotVerifiedError):
			identity_provider.VerifiedIdentity(
				issuer=h.ISSUER, subject="cc198-sub", claims={"sub": "cc198-sub", "iss": OTHER_COMPANY_ISSUER}
			)

	def test_identity_without_subject_is_refused(self):
		with self.assertRaises(identity_provider.IdentityNotVerifiedError):
			identity_provider.VerifiedIdentity(issuer=h.ISSUER, subject=" ", claims={}, tokens={})

	def test_claims_carry_the_subject_and_cannot_change(self):
		identity = identity_provider.VerifiedIdentity(
			issuer=h.ISSUER, subject="cc198-sub", claims={"sub": "cc198-sub"}, tokens={}
		)
		with self.assertRaises(TypeError):
			identity.claims["sub"] = "someone-else"

	def test_subject_must_match_the_claims(self):
		with self.assertRaises(identity_provider.IdentityNotVerifiedError):
			identity_provider.VerifiedIdentity(
				issuer=h.ISSUER, subject="cc198-sub", claims={"sub": "other"}, tokens={}
			)
