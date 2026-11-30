"""Server-side cleanup of session data on sign-out (O-73).

A closed session leaves no activity key and no shell bootstrap cache behind. The user activity key
stays, because other sessions of the same user read it. Keys of other users and other sites stay.
"""

import time
from unittest.mock import patch

import frappe
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity import provider_setup, session_policy
from platform_core.identity.tests import helpers as h
from platform_core.shell import bootstrap
from platform_core.shell.api import BOOTSTRAP_KEY_PREFIX, get_bootstrap

BACKCHANNEL = "/api/method/platform_core.api.keycloak_backchannel_logout"
LOGOUT = "/api/method/platform_core.api.auth.logout"
SID = "77777777-7777-4777-8777-777777777777"
LOGOUT_EMPLOYEE = "cikis.ornek@example.test"
BOOTSTRAP_KEY = f"{BOOTSTRAP_KEY_PREFIX}generation:scope"
# Every bootstrap key version of the user. The check does not trust the constant under test.
ANY_BOOTSTRAP_VERSION = "platform_core:shell:bootstrap:"
BOOTSTRAP_GENERATION_KEY = "platform_core:shell:bootstrap_generation"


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
		frappe_sid = client.get_cookie("sid").value
		self.assertIsNotNone(read(session_policy._session_key(frappe_sid)))
		store_bootstrap(h.AYSE)
		return frappe_sid

	def assert_cleaned(self, frappe_sid: str, user: str = h.AYSE) -> None:
		self.assertIsNone(read(session_policy._session_key(frappe_sid)))
		self.assertIsNone(read(BOOTSTRAP_KEY, user=user))
		# Other sessions of the user still read the user activity key.
		self.assertIsNotNone(read(session_policy._user_key(user)))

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
		frappe_sid = self.client.get_cookie("sid").value
		self.assertIsNotNone(read(session_policy._session_key(frappe_sid)))
		store_bootstrap(LOGOUT_EMPLOYEE)
		self.assertIsNotNone(read(BOOTSTRAP_KEY, user=LOGOUT_EMPLOYEE))

		response = h.request(
			self.client.post, "/", data={"cmd": "web_logout"}, headers=h.csrf_headers(self.client)
		)

		self.assertEqual(response.status_code, 200, response.data[:300])
		cookie = self.client.get_cookie("sid")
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

	def bootstrap_during(self, interleave):
		user = h.AYSE
		session_policy.forget_session(None, user)
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_GENERATION_KEY, user=user)
		self.addCleanup(session_policy.forget_session, None, user)
		frappe.set_user(user)
		self.addCleanup(frappe.set_user, "Administrator")
		payload = {"user": user}

		def build(*args):
			interleave()
			return payload

		with patch.object(bootstrap, "_build_bootstrap", side_effect=build) as builder:
			self.assertEqual(get_bootstrap(user), payload)
		builder.assert_called_once()

	def test_logout_during_bootstrap_build_removes_late_write(self):
		self.bootstrap_during(lambda: session_policy.forget_session(None, h.AYSE))
		self.assertEqual(self.real_bootstrap_keys(h.AYSE), [])

	def test_other_worker_logout_during_build_ignores_local_generation(self):
		def other_worker_logout():
			key = frappe.cache.make_key(BOOTSTRAP_GENERATION_KEY, user=h.AYSE)
			old_generation = read(BOOTSTRAP_GENERATION_KEY, user=h.AYSE)
			session_policy.forget_session(None, h.AYSE)
			# Another worker shares Redis but cannot replace this request's local value.
			frappe.local.cache[key] = old_generation

		self.bootstrap_during(other_worker_logout)
		self.assertEqual(self.real_bootstrap_keys(h.AYSE), [])

	def test_generation_eviction_during_bootstrap_build_removes_late_write(self):
		self.bootstrap_during(lambda: frappe.cache.delete_value(BOOTSTRAP_GENERATION_KEY, user=h.AYSE))
		self.assertEqual(self.real_bootstrap_keys(h.AYSE), [])

	def test_bootstrap_cache_hit_skips_build(self):
		self.bootstrap_during(lambda: None)
		keys = self.real_bootstrap_keys(h.AYSE)
		self.assertEqual(len(keys), 1)
		frappe.local.cache.pop(keys[0], None)
		with patch.object(bootstrap, "_build_bootstrap") as builder:
			self.assertEqual(get_bootstrap(h.AYSE), {"user": h.AYSE})
		builder.assert_not_called()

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

	def test_back_channel_logout_closes_every_session_when_the_cache_cleanup_fails(self):
		# The token jti is spent before the loop. Keycloak cannot resend it, so no session may stay open.
		self.sign_in(self.client)
		self.sign_in(h.new_client())
		self.assertEqual(h.session_count(h.AYSE), 2)

		with patch.object(session_policy, "forget_user_bootstrap", side_effect=ConnectionError("cache")):
			response = self.back_channel(h.logout_payload(sub="sub-ayse", sid=SID))

		self.assertEqual(response.json["message"], {"closed_sessions": 2}, response.data[:300])
		self.assertEqual(h.session_count(h.AYSE), 0)

	def test_native_logout_closes_the_session_when_the_cache_cleanup_fails(self):
		frappe_sid = self.sign_in(self.client)

		with patch.object(session_policy, "forget_user_bootstrap", side_effect=ConnectionError("cache")):
			response = h.request(self.client.post, "/api/method/logout", headers=h.csrf_headers(self.client))

		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(h.session_count(h.AYSE), 0)
		self.client.set_cookie("sid", frappe_sid)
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
