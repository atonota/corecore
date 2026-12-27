"""G-132 address privacy at the identity URL boundary, without a site or database.

These tests call the real URL builders. Cache, session, settings and token verification
are test doubles. They do not prove HTTP authorization or token verification.
The caller supplies the final post-login path. Personal-data-free record aliases and
the UI that creates those paths remain separate work, as recorded in AJA-81.
"""

import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from platform_core.identity import helpers, keycloak_session, session_policy, sign_in, sign_out
from platform_core.identity.exceptions import InvalidRedirect

EMAIL = "privacy@example.test"
# Not assignable: a Turkish national number never starts with 0, so area code 000 cannot exist.
PHONE = "+900001234567"
IDENTITY_NUMBER = "10000000000"  # Invalid checksum: made-up data only.
TAX_NUMBER = "0000000000"
KEYCLOAK_SID = "synthetic-keycloak-session"
FRAPPE_SID = "synthetic-session"
OPAQUE_JWT = "synthetic-jwt"  # Not a credential: the verifier is patched in tests.
PERSONAL_VALUES = (EMAIL, PHONE, IDENTITY_NUMBER, TAX_NUMBER)
PRIVATE_TARGET = f"/app/user/{EMAIL}?phone=%2B{PHONE[1:]}&identity={IDENTITY_NUMBER}&tax={TAX_NUMBER}"
AUTH_PARAMETERS = {
	"client_id",
	"redirect_uri",
	"response_type",
	"scope",
	"state",
	"nonce",
	"code_challenge",
	"code_challenge_method",
}
# The server draws these values at random. A digit run inside them is not a phone number.
RANDOM_PARAMETERS = {"state", "nonce", "code_challenge"}
PHONE_PATTERN = r"(?<![A-Za-z0-9])\+?\d[\d -]{8,}\d(?![A-Za-z0-9])"


class FakeCache:
	"""In-memory stand-in for the RedisWrapper calls of the identity modules."""

	def __init__(self):
		self.values = {}
		self.sets = {}

	def make_key(self, key):
		return key

	def set(self, key, cached_entry, **_options):
		self.values[key] = cached_entry
		return True

	def getdel(self, key):
		return self.values.pop(key, None)

	def set_value(self, key, cached_entry, **_options):
		self.values[key] = cached_entry

	def get_value(self, key, **_options):
		return self.values.get(key)

	def delete_value(self, key):
		self.values.pop(key, None)
		self.sets.pop(key, None)

	def sadd(self, name, member):
		self.sets.setdefault(name, set()).add(member)

	def srem(self, name, member):
		self.sets.get(name, set()).discard(member)

	def smembers(self, name):
		return set(self.sets.get(name, set()))

	def hdel(self, name, key):
		self.values.get(name, {}).pop(key, None)

	def expire_key(self, _name, _seconds):
		pass


def refuse(message, exception):
	raise exception(message)


class TestIdentityUrlPrivacy(TestCase):
	def setUp(self):
		self.settings = SimpleNamespace(
			public_url="https://identity.example.test",
			realm="platform",
			client_id="site-tenant1",
			panel_url="https://tenant.example.test/panel",
			brand_name="Sample Brand",
			issuer="https://identity.example.test/realms/platform",
			jwks_url="https://identity.example.test/realms/platform/protocol/openid-connect/certs",
			other_provider=False,
			internal_url="https://identity.example.test",
		)
		self.cache = FakeCache()
		self.saved = self.cache.values
		self.cookies = {}
		request = SimpleNamespace(content_length=0, scheme="https", cookies=self.cookies)
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(request=request, cookie_manager=Mock(), login_manager=Mock()),
			request=request,
			cache=self.cache,
			db=SimpleNamespace(get_single_value=lambda *args: "01:00"),
			session=SimpleNamespace(user=EMAIL, sid=FRAPPE_SID, data={}),
			log_error=Mock(),
			throw=refuse,
			conf={},
			# G-163: the callback asks for the roles of the user. This user is not an administrator.
			get_roles=lambda _user: [],
		)
		self.enterContext(patch("platform_core.identity.staff.frappe", self.frappe))
		for target, name, replacement in (
			(sign_in, "frappe", self.frappe),
			(sign_out, "frappe", self.frappe),
			(keycloak_session, "frappe", self.frappe),
			(session_policy, "frappe", self.frappe),
			# The shell bootstrap cache belongs to another module and has its own tests.
			(session_policy, "forget_user_bootstrap", Mock()),
			(sign_in, "_", lambda message, **_options: message),
			(sign_in.site_settings, "get", lambda: self.settings),
			(sign_in, "get_url", lambda path: "https://tenant.example.test" + path),
		):
			self.enterContext(patch.object(target, name, replacement))

	def sign_in_like_the_callback(self):
		"""Writes the session values with the same functions that `complete_callback` calls."""
		claims = {"sub": "synthetic-subject", "sid": KEYCLOAK_SID, "auth_time": 1}
		self.frappe.session.data.update(helpers.session_claims(claims, self.settings.issuer))
		self.frappe.session.data.update(session_policy.session_auth_time(claims))
		self.frappe.session.data.update(keycloak_session.session_values(None))
		with patch("frappe.sessions.get_expiry_in_seconds", return_value=3600):
			sign_in.remember_keycloak_session(KEYCLOAK_SID, FRAPPE_SID)
		session_policy.mark_activity(FRAPPE_SID, EMAIL)
		keycloak_session.remember_sign_in(FRAPPE_SID)

	def assert_private_address(self, address):
		decoded = unquote(unquote(address))
		for personal_value in PERSONAL_VALUES:
			self.assertNotIn(personal_value, decoded)
		self.assertNotIn("@", decoded)
		parts = urlsplit(address)
		kept = [
			(name, parameter)
			for name, parameter in parse_qsl(parts.query, keep_blank_values=True)
			if name not in RANDOM_PARAMETERS
		]
		without_random = unquote(unquote(urlunsplit(parts._replace(query=urlencode(kept)))))
		self.assertNotRegex(without_random, PHONE_PATTERN)

	def test_phone_pattern_skips_only_random_values(self):
		base = "https://identity.example.test/auth?client_id=site-tenant1"
		for name in sorted(RANDOM_PARAMETERS):
			with self.subTest(parameter=name):
				self.assert_private_address(f"{base}&{name}=a-12345678901-b")
		for name in ("redirect_uri", "login_hint"):
			with self.subTest(parameter=name):
				with self.assertRaises(AssertionError):
					self.assert_private_address(f"{base}&{name}=a-12345678901-b")

	def assert_authorization_address(self, address, *, forced=False):
		query = parse_qs(urlsplit(address).query, keep_blank_values=True)
		self.assertEqual(set(query), AUTH_PARAMETERS | ({"prompt"} if forced else set()))
		self.assertTrue(all(len(values) == 1 for values in query.values()))
		self.assertEqual(
			query["redirect_uri"],
			["https://tenant.example.test/api/method/sign_in.complete"],
		)
		self.assertEqual(query["scope"], ["openid"])
		if forced:
			self.assertEqual(query["prompt"], ["login"])
		self.assert_private_address(address)
		return query

	def test_personal_return_path_stays_in_server_state(self):
		self.assertTrue(helpers.is_safe_redirect(PRIVATE_TARGET))
		for forced in (False, True):
			with self.subTest(forced=forced):
				url = sign_in.build_login_url(PRIVATE_TARGET, force_login=forced)["login_url"]
				query = self.assert_authorization_address(url, forced=forced)
				record = sign_in._pop_state(query["state"][0])
				self.assertEqual(record["redirect_to"], PRIVATE_TARGET)
				self.assertEqual(record["force_login"], forced)

	def test_callback_forced_reauthentication_does_not_disclose_claims_or_return_path(self):
		url = sign_in.build_login_url(PRIVATE_TARGET)["login_url"]
		state = parse_qs(urlsplit(url).query)["state"][0]
		cookie = self.frappe.local.cookie_manager.set_cookie.call_args.args
		self.cookies[cookie[0]] = cookie[1]
		claims = {
			"email": EMAIL,
			"phone_number": PHONE,
			"identity_number": IDENTITY_NUMBER,
			"tax_number": TAX_NUMBER,
			"sub": "synthetic-subject",
			"sid": KEYCLOAK_SID,
		}
		with (
			patch.object(sign_in, "exchange_code", return_value={"id_token": OPAQUE_JWT}),
			patch("oidc_verify.verify_id_token", return_value=claims),
			patch("platform_core.identity.jwks.jwks_cache", return_value=object()),
			patch.object(sign_in, "resolve_user", return_value=EMAIL),
			patch.object(sign_in.session_policy, "check_fresh_authentication", return_value="force"),
		):
			address = sign_in.complete_callback("synthetic-code", state)
		query = self.assert_authorization_address(address, forced=True)
		self.assertNotEqual(query["state"], [state])
		self.assertEqual(len(self.saved), 1)
		record = json.loads(next(iter(self.saved.values())))
		self.assertEqual(record["redirect_to"], PRIVATE_TARGET)
		self.assertTrue(record["force_login"])
		self.frappe.local.login_manager.login_as.assert_not_called()

	def test_forced_staff_reauthentication_revokes_lost_roles_first(self):
		# AJA-3446: the group loss is already verified. Revocation must not wait for the second login.
		self.frappe.conf = {"platform_staff_login": True}
		url = sign_in.build_login_url(PRIVATE_TARGET)["login_url"]
		state = parse_qs(urlsplit(url).query)["state"][0]
		cookie = self.frappe.local.cookie_manager.set_cookie.call_args.args
		self.cookies[cookie[0]] = cookie[1]
		claims = {"sub": "synthetic-subject", "groups": [], "realm_access": {"roles": []}}
		order = Mock()
		with (
			patch.object(sign_in, "exchange_code", return_value={"id_token": OPAQUE_JWT}),
			patch("oidc_verify.verify_id_token", return_value=claims),
			patch("platform_core.identity.jwks.jwks_cache", return_value=object()),
			patch.object(sign_in, "resolve_user", return_value=EMAIL),
			patch.object(sign_in.session_policy, "check_fresh_authentication", return_value="force"),
			patch.object(sign_in, "_lock_identity_for_sign_in", order.lock),
			patch("platform_core.identity.staff.revoke_staff", order.revoke),
			patch("platform_core.identity.staff.synchronize_staff", order.synchronize),
		):
			address = sign_in.complete_callback("synthetic-code", state)
		self.assert_authorization_address(address, forced=True)
		self.assertEqual(
			[call[0] for call in order.mock_calls],
			["lock", "revoke"],
		)
		order.revoke.assert_called_once_with(EMAIL, claims)
		order.synchronize.assert_not_called()
		self.frappe.local.login_manager.login_as.assert_not_called()

	def test_forced_reauthentication_without_staff_login_does_not_touch_roles(self):
		url = sign_in.build_login_url(PRIVATE_TARGET)["login_url"]
		state = parse_qs(urlsplit(url).query)["state"][0]
		cookie = self.frappe.local.cookie_manager.set_cookie.call_args.args
		self.cookies[cookie[0]] = cookie[1]
		with (
			patch.object(sign_in, "exchange_code", return_value={"id_token": OPAQUE_JWT}),
			patch("oidc_verify.verify_id_token", return_value={"sub": "synthetic-subject"}),
			patch("platform_core.identity.jwks.jwks_cache", return_value=object()),
			patch.object(sign_in, "resolve_user", return_value=EMAIL),
			patch.object(sign_in.session_policy, "check_fresh_authentication", return_value="force"),
			patch.object(sign_in, "_lock_identity_for_sign_in") as lock,
			patch("platform_core.identity.staff.revoke_staff") as revoke,
		):
			sign_in.complete_callback("synthetic-code", state)
		lock.assert_not_called()
		revoke.assert_not_called()

	def test_logout_address_has_only_client_and_configured_panel(self):
		self.sign_in_like_the_callback()
		self.assertEqual(sign_in.frappe_sids_for(KEYCLOAK_SID), [FRAPPE_SID])
		self.assertIsNotNone(keycloak_session.load_state(FRAPPE_SID))
		address = sign_out.logout_current_session()["logout_url"]
		query = parse_qs(urlsplit(address).query, keep_blank_values=True)
		self.assertEqual(
			query,
			{
				"client_id": ["site-tenant1"],
				"post_logout_redirect_uri": [self.settings.panel_url],
			},
		)
		self.assert_private_address(address)
		self.frappe.local.login_manager.logout.assert_called_once_with()
		# No server-side trace of the closed session may stay behind.
		self.assertEqual(sign_in.frappe_sids_for(KEYCLOAK_SID), [])
		self.assertIsNone(keycloak_session.load_state(FRAPPE_SID))
		self.assertEqual([key for key in self.cache.values if FRAPPE_SID in key], [])

	def test_invalid_return_path_is_not_echoed_in_the_error(self):
		for target in (f"https://external.example.test/{EMAIL}", f"//{PHONE}/", f"/{IDENTITY_NUMBER}\n"):
			with self.subTest(target=target):
				with self.assertRaises(InvalidRedirect) as caught:
					sign_in.build_login_url(target)
				self.assertEqual(
					str(caught.exception), "Redirect target must be a relative path on this site."
				)
				for personal_value in PERSONAL_VALUES:
					self.assertNotIn(personal_value, str(caught.exception))
		self.assertEqual(self.saved, {})
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()
