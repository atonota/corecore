"""G-43: Frappe password and session settings on install and migrate (AJA-2278).

Expected values come from the G-43 requirement:
- password policy on, minimum score 3,
- 5 failed sign-ins in a row, then a 300 second lock,
- sign-out on password reset, reset link valid for 900 seconds, at most 3 reset mails,
- document share keys valid for 7 days,
- a cookie session ends after 1 hour idle and after 24 hours in total.
"""

import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import frappe
from frappe.tests.test_api import FrappeAPITestCase
from frappe.utils import get_datetime, now_datetime

from platform_core.identity import provider_setup, session_policy
from platform_core.identity.tests import helpers as h

EXPECTED = {
	"session_expiry": "01:00",
	"enable_password_policy": 1,
	"minimum_password_score": "3",
	"allow_consecutive_login_attempts": 5,
	"allow_login_after_fail": 300,
	"logout_on_password_reset": 1,
	"reset_password_link_expiry_duration": 900,
	"password_reset_limit": 3,
	"document_share_key_expiry": 7,
}
# Values that differ from G-43. Frappe's own defaults are used where they differ.
WRONG = {
	"session_expiry": "170:00",
	"enable_password_policy": 0,
	"minimum_password_score": "2",
	"allow_consecutive_login_attempts": 10,
	"allow_login_after_fail": 60,
	"logout_on_password_reset": 0,
	"reset_password_link_expiry_duration": 1200,
	"password_reset_limit": 10,
	"document_share_key_expiry": 30,
}
# Values an administrator may choose that are stricter than G-43. A migrate must keep them.
STRICTER = {
	"minimum_password_score": "4",
	"allow_consecutive_login_attempts": 3,
	"allow_login_after_fail": 600,
	"reset_password_link_expiry_duration": 600,
	"password_reset_limit": 1,
	"document_share_key_expiry": 3,
}
# Zero switches these limits off in Frappe, so zero is weaker than any G-43 value.
SWITCHED_OFF = (
	"allow_consecutive_login_attempts",
	"allow_login_after_fail",
	"reset_password_link_expiry_duration",
	"password_reset_limit",
	"document_share_key_expiry",
)


def _current() -> dict:
	return {field: frappe.db.get_single_value("System Settings", field) for field in EXPECTED}


def _normalized(values: dict) -> dict:
	return {field: type(EXPECTED[field])(stored) for field, stored in values.items()}


def _query(location: str) -> dict:
	return {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}


def _restore(previous: dict) -> None:
	"""Writes the old values back for good, so later test modules see the site as it was."""
	frappe.db.set_single_value("System Settings", dict(previous))
	frappe.db.commit()
	frappe.clear_cache()


class TestPasswordSessionSettings(FrappeAPITestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.addClassCleanup(_restore, _current())

	def setUp(self):
		super().setUp()
		# The weak values are never committed: a run that stops halfway leaves the site unchanged.
		self.addCleanup(frappe.db.rollback)
		# Frappe adds `modified` and `modified_by` to the dict it gets, so pass a copy.
		frappe.db.set_single_value("System Settings", dict(WRONG))

	def test_weak_setup_values_are_not_committed(self):
		frappe.db.rollback()
		self.assertNotEqual(_normalized(_current()), WRONG)

	def test_apply_keeps_a_stricter_value(self):
		session_policy.apply()
		for field, stricter in STRICTER.items():
			with self.subTest(field=field):
				frappe.db.set_single_value("System Settings", field, stricter)
				session_policy.apply()
				stored = frappe.db.get_single_value("System Settings", field)
				self.assertEqual(type(stricter)(stored), stricter)

	def test_apply_replaces_a_limit_that_is_switched_off(self):
		session_policy.apply()
		for field in SWITCHED_OFF:
			with self.subTest(field=field):
				frappe.db.set_single_value("System Settings", field, 0)
				session_policy.apply()
				stored = frappe.db.get_single_value("System Settings", field)
				self.assertEqual(type(EXPECTED[field])(stored), EXPECTED[field])

	def test_idle_limit_is_always_the_exact_value(self):
		# The idle limit must equal the Keycloak clients, so a shorter value is replaced too.
		session_policy.apply()
		frappe.db.set_single_value("System Settings", "session_expiry", "00:30")
		session_policy.apply()
		self.assertEqual(frappe.db.get_single_value("System Settings", "session_expiry"), "01:00")

	def test_policy_lists_every_g43_setting(self):
		self.assertEqual(session_policy.SYSTEM_SETTINGS, EXPECTED)

	def test_install_and_migrate_run_the_policy(self):
		self.assertIn("platform_core.identity.session_policy.apply", frappe.get_hooks("after_install"))
		self.assertIn("platform_core.identity.session_policy.apply", frappe.get_hooks("after_migrate"))

	def test_apply_writes_each_setting(self):
		session_policy.apply()
		current = _current()
		for field, expected in EXPECTED.items():
			with self.subTest(field=field):
				self.assertEqual(type(expected)(current[field]), expected)

	def test_second_apply_gives_the_same_result(self):
		session_policy.apply()
		first = _normalized(_current())
		session_policy.apply()
		self.assertEqual(_normalized(_current()), first)
		self.assertEqual(first, EXPECTED)

	def test_apply_restores_a_single_changed_setting(self):
		session_policy.apply()
		for field, wrong in WRONG.items():
			with self.subTest(field=field):
				frappe.db.set_single_value("System Settings", field, wrong)
				session_policy.apply()
				stored = frappe.db.get_single_value("System Settings", field)
				self.assertEqual(type(EXPECTED[field])(stored), EXPECTED[field])

	def test_frappe_reads_the_written_values(self):
		session_policy.apply()
		self.assertEqual(frappe.sessions.get_expiry_in_seconds(), session_policy.IDLE_SECONDS)
		settings = frappe.get_cached_doc("System Settings")
		self.assertEqual(settings.minimum_password_score, "3")
		self.assertEqual(settings.allow_login_after_fail, 300)


class TestSessionMaxLifespan(FrappeAPITestCase):
	"""A cookie session ends 24 hours after sign-in, even with recent real activity."""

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
		frappe.cache.delete_keys(session_policy.ACTIVITY_PREFIX)
		self.addCleanup(h.clear_links)
		self.client = h.new_client()
		response = h.login_with_keycloak(self.client, h.userinfo("sub-ayse", h.AYSE))
		self.assertEqual(response.status_code, 302)
		self.sid = self.client.get_cookie("sid").value

	def request_with_creation(self, creation):
		session = frappe.cache.hget("session", self.sid)
		session["data"]["creation"] = creation
		frappe.cache.hset("session", self.sid, session)
		# Real activity just now: only the total lifespan can end the session.
		session_policy.mark_activity(self.sid, h.AYSE)
		return h.request(self.client.get, "/api/method/frappe.auth.get_logged_user")

	def request_at_session_age(self, seconds):
		return self.request_with_creation(str(get_datetime(now_datetime()) - timedelta(seconds=seconds)))

	def sign_in_with_old_authentication(self):
		"""A new sign-in where Keycloak still has its cookie: `auth_time` is two hours old."""
		client = h.new_client()
		_started, query = h.start_login(client)
		token = h.id_token(query, h.userinfo("sub-ayse", h.AYSE), auth_time=int(time.time()) - 7200)
		return client, h.finish_login(client, query, token)

	def test_policy_lifespan_is_24_hours(self):
		self.assertEqual(session_policy.MAX_LIFESPAN_SECONDS, 24 * 3600)

	def test_session_younger_than_24_hours_stays(self):
		response = self.request_at_session_age(24 * 3600 - 60)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"], h.AYSE)
		h.refresh()
		self.assertEqual(frappe.db.count("Sessions", {"sid": self.sid}), 1)

	def test_session_older_than_24_hours_ends_despite_activity(self):
		response = self.request_at_session_age(24 * 3600)
		self.assertEqual(response.status_code, 401)
		self.assertEqual(response.json["exc_type"], "SessionExpired")
		h.refresh()
		self.assertEqual(frappe.db.count("Sessions", {"sid": self.sid}), 0)

	def test_sign_in_stores_the_creation_time_the_limit_reads(self):
		# The limit reads `creation` from the session data. This fails if Frappe stops writing it.
		session = frappe.cache.hget("session", self.sid)
		creation = session["data"].get("creation")
		self.assertTrue(creation)
		self.assertLess(abs((get_datetime(now_datetime()) - get_datetime(creation)).total_seconds()), 300)

	def test_session_without_creation_time_ends(self):
		response = self.request_with_creation(None)
		self.assertEqual(response.status_code, 401)
		self.assertEqual(response.json["exc_type"], "SessionExpired")
		h.refresh()
		self.assertEqual(frappe.db.count("Sessions", {"sid": self.sid}), 0)

	def test_after_24_hours_the_next_sign_in_authenticates_again(self):
		self.assertEqual(self.request_at_session_age(24 * 3600).status_code, 401)
		_client, response = self.sign_in_with_old_authentication()
		self.assertEqual(response.status_code, 302, response.data[:300])
		self.assertEqual(_query(response.headers["Location"]).get("prompt"), "login")

	def test_activity_in_another_browser_does_not_skip_the_new_authentication(self):
		self.assertEqual(self.request_at_session_age(24 * 3600).status_code, 401)
		session_policy.mark_activity(None, h.AYSE)
		client, response = self.sign_in_with_old_authentication()
		self.assertEqual(_query(response.headers["Location"]).get("prompt"), "login")
		self.assertEqual(h.logged_user(client), "Guest")

	def sign_in_while_active(self, auth_time):
		"""A new sign-in by a user with real activity in the last hour and no open demand."""
		session_policy.mark_activity(None, h.AYSE)
		client = h.new_client()
		_started, query = h.start_login(client)
		token = h.id_token(query, h.userinfo("sub-ayse", h.AYSE), auth_time=auth_time)
		return client, h.finish_login(client, query, token)

	def test_activity_does_not_renew_a_keycloak_sign_in_older_than_24_hours(self):
		# Review 3 finding 1: the Keycloak cookie lives 30 days. Activity alone must not start a new 24 hours.
		client, response = self.sign_in_while_active(int(time.time()) - 24 * 3600)
		self.assertEqual(_query(response.headers["Location"]).get("prompt"), "login")
		self.assertEqual(h.logged_user(client), "Guest")

	def test_activity_does_not_replace_a_missing_auth_time(self):
		client, response = self.sign_in_while_active(None)
		self.assertEqual(_query(response.headers["Location"]).get("prompt"), "login")
		self.assertEqual(h.logged_user(client), "Guest")

	def test_activity_keeps_a_keycloak_sign_in_younger_than_24_hours(self):
		client, response = self.sign_in_while_active(int(time.time()) - 24 * 3600 + 120)
		self.assertNotIn("prompt=login", response.headers["Location"])
		self.assertEqual(h.logged_user(client), h.AYSE)

	def test_sign_in_stores_the_keycloak_auth_time(self):
		session = frappe.cache.hget("session", self.sid)
		self.assertLess(abs(time.time() - session["data"]["keycloak_auth_time"]), 300)

	def test_lifespan_counts_from_the_keycloak_sign_in(self):
		# A Frappe session opened just now on a 24 hour old Keycloak sign-in ends.
		session = frappe.cache.hget("session", self.sid)
		session["data"]["keycloak_auth_time"] = int(time.time()) - 24 * 3600
		frappe.cache.hset("session", self.sid, session)
		session_policy.mark_activity(self.sid, h.AYSE)
		response = h.request(self.client.get, "/api/method/frappe.auth.get_logged_user")
		self.assertEqual(response.status_code, 401)
		self.assertEqual(response.json["exc_type"], "SessionExpired")

	def test_fresh_authentication_ends_the_demand(self):
		self.assertEqual(self.request_at_session_age(24 * 3600).status_code, 401)
		client, response = self.sign_in_with_old_authentication()
		again = _query(response.headers["Location"])
		done = h.finish_login(client, again, h.id_token(again, h.userinfo("sub-ayse", h.AYSE)))
		self.assertEqual(done.status_code, 302, done.data[:300])
		self.assertEqual(h.logged_user(client), h.AYSE)
		# The user is active again. A later sign-in in the same hour continues without a new prompt.
		_other, later = self.sign_in_with_old_authentication()
		self.assertNotIn("prompt=login", later.headers["Location"])
