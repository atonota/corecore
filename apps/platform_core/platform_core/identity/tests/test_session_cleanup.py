"""Server-side cleanup of session data on sign-out (O-73).

A closed session leaves no activity key and no shell bootstrap cache behind. The user activity key
stays, because other sessions of the same user read it. Keys of other users and other sites stay.
"""

import time
from unittest.mock import patch

import frappe
from frappe.sessions import delete_session
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity import keycloak_session, provider_setup, session_policy, sign_in, sign_out
from platform_core.identity.tests import helpers as h
from platform_core.shell.api import BOOTSTRAP_KEY_PREFIX, get_bootstrap

BACKCHANNEL = "/api/method/platform_core.api.keycloak_backchannel_logout"
LOGOUT = "/api/method/platform_core.api.auth.logout"
SID = "77777777-7777-4777-8777-777777777777"
LOGOUT_EMPLOYEE = "cikis.ornek@example.test"
BOOTSTRAP_KEY = f"{BOOTSTRAP_KEY_PREFIX}generation:scope"
# Every bootstrap key version of the user. The check does not trust the constant under test.
ANY_BOOTSTRAP_VERSION = "platform_core:shell:bootstrap:"


def read(key: str, user: str | None = None):
	return frappe.cache.get_value(key, user=user, expires=True, use_local_cache=False)


def store_bootstrap(user: str) -> None:
	frappe.cache.set_value(BOOTSTRAP_KEY, {"user": user}, user=user, expires_in_sec=60)


class TestSessionCleanup(FrappeAPITestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.settings = h.SiteSettings().__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		for email in h.SAMPLE_USERS:
			h.ensure_user(email)
		h.refresh()
		cls.key = h.key()
		cls.patcher = h.jwks_patch(cls.key)
		cls.patcher.start()
		cls.addClassCleanup(cls.patcher.stop)

	@classmethod
	def tearDownClass(cls):
		h.clear_links()
		super().tearDownClass()

	def setUp(self):
		super().setUp()
		h.clear_links()
		self.client = h.new_client()
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_KEY, user=h.AYSE)
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_KEY, user=h.MEHMET)

	def sign_in(self, client, sid: str | None = SID) -> str:
		h.login_with_keycloak(client, h.userinfo("sub-ayse", h.AYSE, sid=sid))
		frappe_sid = client.get_cookie("sid", frappe.local.site).value
		self.assertIsNotNone(read(session_policy._session_key(frappe_sid)))
		store_bootstrap(h.AYSE)
		return frappe_sid

	def assert_cleaned(self, frappe_sid: str, user: str = h.AYSE) -> None:
		self.assertIsNone(read(session_policy._session_key(frappe_sid)))
		self.assertIsNone(read(BOOTSTRAP_KEY, user=user))
		# Other sessions of the user still read the user activity key.
		self.assertIsNotNone(read(session_policy._user_key(user)))

	def store_tokens(self, frappe_sid: str) -> None:
		for key in (keycloak_session._token_key(frappe_sid), keycloak_session._access_key(frappe_sid)):
			frappe.cache.set_value(key, "TEST-ONLY-encrypted", expires_in_sec=60)

	def assert_no_tokens(self, frappe_sid: str) -> None:
		self.assertIsNone(read(keycloak_session._token_key(frappe_sid)))
		self.assertIsNone(read(keycloak_session._access_key(frappe_sid)))
		# A token request that was in flight during the sign-out stores nothing either.
		self.assertFalse(keycloak_session._store_token(frappe_sid, "late-token"))
		self.assertIsNone(read(keycloak_session._token_key(frappe_sid)))

	def real_bootstrap_keys(self, user: str) -> list:
		return frappe.cache.get_keys(f"user:{user}:{ANY_BOOTSTRAP_VERSION}")

	def build_real_bootstrap(self, user: str) -> None:
		frappe.set_user(user)
		try:
			get_bootstrap(user)
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(self.real_bootstrap_keys(user))

	def back_channel(self, payload: dict):
		return h.request(
			h.new_client().post,
			BACKCHANNEL,
			data={"logout_token": self.key.sign(payload)},
			content_type="application/x-www-form-urlencoded",
		)

	def test_logout_clears_session_activity_and_bootstrap_cache(self):
		frappe_sid = self.sign_in(self.client)
		response = h.request(self.client.post, LOGOUT, headers=h.csrf_headers(self.client))
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assert_cleaned(frappe_sid)

	def test_native_logout_clears_session_activity_and_bootstrap_cache(self):
		frappe_sid = self.sign_in(self.client)
		self.assertIsNotNone(read(BOOTSTRAP_KEY, user=h.AYSE))

		response = h.request(self.client.post, "/api/method/logout", headers=h.csrf_headers(self.client))

		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assert_cleaned(frappe_sid)

	def test_every_sign_out_path_removes_the_tokens_of_the_session(self):
		def native():
			h.request(self.client.post, "/api/method/logout", headers=h.csrf_headers(self.client))

		def by_sid():
			self.back_channel(h.logout_payload(sub="sub-ayse", sid=SID))

		def by_subject():
			self.back_channel(h.logout_payload(sub="sub-ayse", sid="88888888-8888-4888-8888-888888888888"))

		def by_sid_after_the_row_is_gone():
			h.refresh()
			delete_session(frappe_sid, user=h.AYSE, reason="Test")
			by_sid()

		for close in (native, by_sid, by_subject, by_sid_after_the_row_is_gone):
			with self.subTest(close.__name__):
				self.client = h.new_client()
				frappe_sid = self.sign_in(self.client)
				self.store_tokens(frappe_sid)
				close()
				self.assertEqual(h.session_count(h.AYSE), 0)
				self.assert_no_tokens(frappe_sid)

	def test_an_open_session_closes_when_the_cleanup_of_a_gone_session_fails(self):
		gone_sid = self.sign_in(self.client)
		h.refresh()
		delete_session(gone_sid, user=h.AYSE, reason="Test")
		open_sid = self.sign_in(h.new_client())
		self.store_tokens(open_sid)
		forget = keycloak_session.forget

		def fail_for_the_gone_session(sid, **kwargs):
			if sid == gone_sid:
				raise ConnectionError("cache")
			return forget(sid, **kwargs)

		with (
			patch.object(sign_in, "frappe_sids_for", return_value=[gone_sid, open_sid]),
			patch.object(keycloak_session, "forget", side_effect=fail_for_the_gone_session),
		):
			self.back_channel(h.logout_payload(sub="sub-ayse", sid=SID))
		h.refresh()
		self.assertEqual(h.session_count(h.AYSE), 0)
		self.assert_no_tokens(open_sid)

	def test_native_logout_closes_the_session_when_the_token_cleanup_fails(self):
		self.sign_in(self.client)
		with patch.object(keycloak_session, "forget", side_effect=ConnectionError("cache")):
			response = h.request(self.client.post, "/api/method/logout", headers=h.csrf_headers(self.client))
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(h.session_count(h.AYSE), 0)

	def test_web_logout_command_clears_session_activity_and_bootstrap_cache(self):
		# The Website User allowlist only permits the native logout method.
		role = h.ensure_role("Kimlik Test Employee", 1)
		h.ensure_user(LOGOUT_EMPLOYEE, user_type="System User", roles=[role])
		frappe.get_doc("User", LOGOUT_EMPLOYEE).add_roles(role)
		self.addCleanup(h.clear_links, LOGOUT_EMPLOYEE)
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_KEY, user=LOGOUT_EMPLOYEE)
		session_policy.mark_activity(None, LOGOUT_EMPLOYEE)
		h.refresh()
		h.login_with_keycloak(self.client, h.userinfo("sub-cikis", LOGOUT_EMPLOYEE, sid=SID))
		frappe_sid = self.client.get_cookie("sid", frappe.local.site).value
		self.assertIsNotNone(read(session_policy._session_key(frappe_sid)))
		store_bootstrap(LOGOUT_EMPLOYEE)
		self.assertIsNotNone(read(BOOTSTRAP_KEY, user=LOGOUT_EMPLOYEE))

		response = h.request(
			self.client.post, "/", data={"cmd": "web_logout"}, headers=h.csrf_headers(self.client)
		)

		self.assertEqual(response.status_code, 200, response.data[:300])
		cookie = self.client.get_cookie("sid", frappe.local.site)
		self.assertNotEqual(cookie.value if cookie else None, frappe_sid)
		self.assert_cleaned(frappe_sid, user=LOGOUT_EMPLOYEE)

	def test_idle_logout_clears_session_activity_and_bootstrap_cache(self):
		frappe_sid = self.sign_in(self.client)
		frappe.cache.set_value(
			session_policy._session_key(frappe_sid),
			int(time.time()) - session_policy.IDLE_SECONDS - 1,
			expires_in_sec=session_policy.IDLE_SECONDS,
		)
		self.assertIsNotNone(read(BOOTSTRAP_KEY, user=h.AYSE))

		response = h.request(self.client.get, "/api/method/frappe.auth.get_logged_user")

		self.assertEqual(response.status_code, 401, response.data[:300])
		self.assertEqual(response.json.get("exc_type"), "SessionExpired")
		self.assert_cleaned(frappe_sid)

	def test_back_channel_logout_clears_v1_and_v2_bootstrap_cache(self):
		self.sign_in(self.client)
		keys = ("platform_core:shell:bootstrap:v1:generation:scope", BOOTSTRAP_KEY)
		for key in keys:
			frappe.cache.set_value(key, {"user": h.AYSE}, user=h.AYSE, expires_in_sec=60)
			self.addCleanup(frappe.cache.delete_value, key, user=h.AYSE)
			self.assertIsNotNone(read(key, user=h.AYSE))

		response = self.back_channel(h.logout_payload(sub="sub-ayse", sid=SID))

		self.assertEqual(response.json["message"], {"closed_sessions": 1}, response.data[:300])
		for key in keys:
			self.assertIsNone(read(key, user=h.AYSE), key)

	def test_logout_clears_the_key_written_by_get_bootstrap(self):
		frappe_sid = self.sign_in(self.client)
		self.build_real_bootstrap(h.AYSE)
		response = h.request(self.client.post, LOGOUT, headers=h.csrf_headers(self.client))
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(self.real_bootstrap_keys(h.AYSE), [])
		self.assert_cleaned(frappe_sid)

	def test_back_channel_logout_clears_the_key_written_by_get_bootstrap(self):
		frappe_sid = self.sign_in(self.client)
		self.build_real_bootstrap(h.AYSE)
		response = self.back_channel(h.logout_payload(sub="sub-ayse", sid=SID))
		self.assertEqual(response.json["message"], {"closed_sessions": 1}, response.data[:300])
		self.assertEqual(self.real_bootstrap_keys(h.AYSE), [])
		self.assert_cleaned(frappe_sid)

	def test_back_channel_logout_by_sid_clears_the_same_keys(self):
		frappe_sid = self.sign_in(self.client)
		response = self.back_channel(h.logout_payload(sub="sub-ayse", sid=SID))
		self.assertEqual(response.json["message"], {"closed_sessions": 1}, response.data[:300])
		self.assert_cleaned(frappe_sid)

	def test_back_channel_logout_by_subject_clears_the_same_keys(self):
		frappe_sid = self.sign_in(self.client, sid=None)
		response = self.back_channel(
			h.logout_payload(sub="sub-ayse", sid="88888888-8888-4888-8888-888888888888")
		)
		self.assertEqual(response.json["message"], {"closed_sessions": 1}, response.data[:300])
		self.assert_cleaned(frappe_sid)

	def test_logout_keeps_the_bootstrap_cache_of_other_users(self):
		self.sign_in(self.client)
		store_bootstrap(h.MEHMET)
		h.request(self.client.post, LOGOUT, headers=h.csrf_headers(self.client))
		self.assertEqual(read(BOOTSTRAP_KEY, user=h.MEHMET), {"user": h.MEHMET})

	def assert_bootstrap_cleared_once(self, payload: dict) -> None:
		with patch.object(
			session_policy, "forget_user_bootstrap", wraps=session_policy.forget_user_bootstrap
		) as cleanup:
			response = self.back_channel(payload)
		self.assertEqual(response.json["message"], {"closed_sessions": 2}, response.data[:300])
		# The cache search runs once per user, not once per closed session (AJA-3292).
		cleanup.assert_called_once_with(h.AYSE)
		self.assertIsNone(read(BOOTSTRAP_KEY, user=h.AYSE))

	def test_back_channel_logout_by_sid_clears_the_bootstrap_cache_once(self):
		self.sign_in(self.client)
		self.sign_in(h.new_client())
		self.assertEqual(h.session_count(h.AYSE), 2)
		self.assert_bootstrap_cleared_once(h.logout_payload(sub="sub-ayse", sid=SID))

	def test_back_channel_logout_by_subject_clears_the_bootstrap_cache_once(self):
		self.sign_in(self.client, sid=None)
		self.sign_in(h.new_client(), sid=None)
		self.assertEqual(h.session_count(h.AYSE), 2)
		self.assert_bootstrap_cleared_once(
			h.logout_payload(sub="sub-ayse", sid="88888888-8888-4888-8888-888888888888")
		)

	def test_partial_logout_clears_the_cache_of_the_closed_session(self):
		with (
			patch.object(sign_out, "delete_session", side_effect=[None, RuntimeError("second session")]),
			patch.object(session_policy, "forget_session"),
			patch.object(sign_out.keycloak_session, "forget"),
			patch.object(session_policy, "forget_user_cache") as clear,
			self.assertRaisesRegex(RuntimeError, "second session"),
		):
			sign_out._close_sessions([("first", LOGOUT_EMPLOYEE), ("second", "other@example.test")])
		clear.assert_called_once_with(LOGOUT_EMPLOYEE)

	def test_keycloak_cleanup_error_keeps_the_user_cache_cleanup(self):
		with (
			patch.object(sign_out, "delete_session"),
			patch.object(session_policy, "forget_session"),
			patch.object(sign_out.keycloak_session, "forget", side_effect=RuntimeError("link")),
			patch.object(session_policy, "forget_user_cache") as clear,
			self.assertRaisesRegex(RuntimeError, "link"),
		):
			sign_out._close_sessions([("first", LOGOUT_EMPLOYEE)])
		clear.assert_called_once_with(LOGOUT_EMPLOYEE)

	def test_back_channel_logout_closes_every_session_when_the_cache_cleanup_fails(self):
		# The token jti is spent before the loop. Keycloak cannot resend it, so no session may stay open.
		self.sign_in(self.client)
		self.sign_in(h.new_client())
		self.assertEqual(h.session_count(h.AYSE), 2)

		with patch.object(session_policy, "forget_user_bootstrap", side_effect=ConnectionError("cache")):
			response = self.back_channel(h.logout_payload(sub="sub-ayse", sid=SID))

		self.assertEqual(response.json["message"], {"closed_sessions": 2}, response.data[:300])
		self.assertEqual(h.session_count(h.AYSE), 0)

	def test_platform_logout_closes_the_session_when_the_cache_cleanup_fails(self):
		frappe_sid = self.sign_in(self.client)
		self.assertEqual(h.session_count(h.AYSE), 1)

		with patch.object(
			session_policy, "forget_user_bootstrap", side_effect=ConnectionError("cache")
		) as cleanup:
			response = h.request(self.client.post, LOGOUT, headers=h.csrf_headers(self.client))

		cleanup.assert_any_call(h.AYSE)
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(h.session_count(h.AYSE), 0)
		self.client.set_cookie("sid", frappe_sid, domain=frappe.local.site)
		self.assertEqual(h.logged_user(self.client), "Guest")

	def test_idle_logout_closes_the_session_when_the_cache_cleanup_fails(self):
		frappe_sid = self.sign_in(self.client)
		self.assertEqual(h.session_count(h.AYSE), 1)
		frappe.cache.set_value(
			session_policy._session_key(frappe_sid),
			int(time.time()) - session_policy.IDLE_SECONDS - 1,
			expires_in_sec=session_policy.IDLE_SECONDS,
		)

		with patch.object(
			session_policy, "forget_user_bootstrap", side_effect=ConnectionError("cache")
		) as cleanup:
			response = h.request(self.client.get, "/api/method/frappe.auth.get_logged_user")

		cleanup.assert_any_call(h.AYSE)
		self.assertEqual(response.status_code, 401, response.data[:300])
		self.assertEqual(response.json.get("exc_type"), "SessionExpired")
		self.assertEqual(h.session_count(h.AYSE), 0)
		self.client.set_cookie("sid", frappe_sid, domain=frappe.local.site)
		self.assertEqual(h.logged_user(self.client), "Guest")

	def test_native_logout_closes_the_session_when_the_cache_cleanup_fails(self):
		frappe_sid = self.sign_in(self.client)

		with patch.object(session_policy, "forget_user_bootstrap", side_effect=ConnectionError("cache")):
			response = h.request(self.client.post, "/api/method/logout", headers=h.csrf_headers(self.client))

		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(h.session_count(h.AYSE), 0)
		self.client.set_cookie("sid", frappe_sid, domain=frappe.local.site)
		self.assertEqual(h.logged_user(self.client), "Guest")


class TestForgetSession(FrappeAPITestCase):
	"""Unit checks of the single cleanup function on the local Redis."""

	def test_cleanup_stays_inside_the_site_prefix(self):
		user = "cleanup@example.com"
		sid = "cleanup-sid"
		other_site = [
			f"other_site_db|{session_policy._session_key(sid)}",
			f"other_site_db|user:{user}:{BOOTSTRAP_KEY}",
		]
		for key in other_site:
			frappe.cache.set(key, "1", ex=60)
			self.addCleanup(frappe.cache.delete, key)
		frappe.cache.set_value(session_policy._session_key(sid), int(time.time()), expires_in_sec=60)
		frappe.cache.set_value(session_policy._user_key(user), int(time.time()), expires_in_sec=60)
		self.addCleanup(frappe.cache.delete_value, session_policy._user_key(user))
		store_bootstrap(user)

		session_policy.forget_session(sid, user)

		self.assertIsNone(read(session_policy._session_key(sid)))
		self.assertIsNone(read(BOOTSTRAP_KEY, user=user))
		self.assertIsNotNone(read(session_policy._user_key(user)))
		for key in other_site:
			self.assertEqual(frappe.cache.get(key), b"1", key)

	def test_glob_characters_in_the_user_name_match_only_that_user(self):
		wildcard = "a*@example.com"
		neighbour = "ab@example.com"
		store_bootstrap(wildcard)
		store_bootstrap(neighbour)
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_KEY, user=neighbour)

		session_policy.forget_session(None, wildcard)

		self.assertIsNone(read(BOOTSTRAP_KEY, user=wildcard))
		self.assertEqual(read(BOOTSTRAP_KEY, user=neighbour), {"user": neighbour})

	def test_bootstrap_cache_is_cleared_when_the_activity_key_delete_fails(self):
		user = "cleanup-split@example.com"
		store_bootstrap(user)
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_KEY, user=user)

		with patch.object(session_policy, "_session_key", side_effect=ConnectionError("cache")):
			session_policy.forget_session("cleanup-split-sid", user)

		self.assertIsNone(read(BOOTSTRAP_KEY, user=user))
