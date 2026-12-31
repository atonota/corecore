"""G-43: exact O-25 idle boundary through authenticated HTTP requests.

The one-hour product decision supersedes the older twelve-hour site text.
Keycloak exchange is faked; Frappe sessions, Redis and request hooks are real.
"""

import time
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.tests.test_api import FrappeAPITestCase
from frappe.utils import get_datetime

from platform_core.identity import provider_setup, session_policy
from platform_core.identity.tests import helpers as h
from platform_core.session_storage import stored_sid


class TestSessionBoundaryContract(FrappeAPITestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		settings = h.SiteSettings()
		settings.__enter__()
		cls.addClassCleanup(settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		h.ensure_user(h.AYSE)
		h.refresh()
		verification = h.jwks_patch()
		verification.start()
		cls.addClassCleanup(verification.stop)

	def setUp(self):
		super().setUp()
		h.clear_links()
		h.reset_rate_limits()
		self.addCleanup(h.clear_links)
		self.client = h.new_client()
		response = h.login_with_keycloak(self.client, h.userinfo("sub-ayse", h.AYSE))
		self.assertEqual(response.status_code, 302)
		cookie = self.client.get_cookie("sid", domain=frappe.local.site)
		self.assertIsNotNone(cookie)
		self.activity_key = session_policy._session_key(cookie.value)
		self.sid = stored_sid(cookie.value)
		h.refresh()
		self.assertEqual(frappe.db.count("Sessions", {"sid": self.sid}), 1)

	def get_logged_user(self, now, *, authorization=False, now_datetime=None):
		headers = {"Authorization": "Bearer unrelated-token"} if authorization else {}
		# Only the clock is frozen. The real hook and session deletion must execute.
		with ExitStack() as clock:
			clock.enter_context(patch.object(session_policy.time, "time", return_value=now))
			if now_datetime:
				clock.enter_context(patch.object(session_policy, "now_datetime", return_value=now_datetime))
			return h.request(self.client.get, "/api/method/frappe.auth.get_logged_user", headers=headers)

	def request_at_idle_age(self, seconds):
		"""The activity key is still in Redis and holds an activity `seconds` ago."""
		now = int(time.time())
		frappe.cache.set_value(self.activity_key, now - seconds, expires_in_sec=3600)
		return self.get_logged_user(now)

	def request_after_activity_key_expired(self, seconds, *, authorization=False):
		"""Redis has dropped the activity key, as it does at the idle limit (`mark_activity`).

		The hook then measures from the session creation. The last activity was the sign-in,
		`seconds` ago on the frozen clock.
		"""
		frappe.cache.delete_value(self.activity_key)
		self.assertIsNone(frappe.cache.get_value(self.activity_key, expires=True, use_local_cache=False))
		record = frappe.cache.hget("session", self.sid)
		# Frappe 16.68 caches the session data directly, older releases wrap it.
		created_at = get_datetime(record.get("data", record)["creation"])
		at = created_at + timedelta(seconds=seconds)
		return self.get_logged_user(time.time(), authorization=authorization, now_datetime=at)

	def assert_session_stays(self, response):
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"], h.AYSE)
		h.refresh()
		self.assertEqual(frappe.db.count("Sessions", {"sid": self.sid}), 1)

	def assert_session_ended(self, response):
		self.assertEqual(response.status_code, 401)
		self.assertEqual(response.json["exc_type"], "SessionExpired")
		h.refresh()
		self.assertEqual(frappe.db.count("Sessions", {"sid": self.sid}), 0)
		# `hexists` asks Redis itself. `hget` would answer from the cache of this test process.
		self.assertFalse(frappe.cache.hexists("session", self.sid))

	def test_one_second_before_idle_limit_keeps_the_session(self):
		self.assert_session_stays(self.request_at_idle_age(3599))

	def test_one_second_before_idle_limit_keeps_the_session_without_activity_key(self):
		self.assert_session_stays(self.request_after_activity_key_expired(3599))

	def test_exact_idle_limit_ends_the_session(self):
		# At the exact limit the activity key no longer exists. A test that keeps the key alive
		# would pass even if a missing key left the session open.
		self.assert_session_ended(self.request_after_activity_key_expired(3600))

	def test_authorization_header_cannot_extend_an_expired_cookie_session(self):
		self.assert_session_ended(self.request_after_activity_key_expired(3600, authorization=True))
