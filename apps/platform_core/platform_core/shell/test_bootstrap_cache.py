"""Verify bootstrap caching respects the active session and permission generation."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from platform_core.shell import bootstrap
from platform_core.shell.bootstrap import SidebarContext, get_bootstrap
from platform_core.shell.cache import (
	bootstrap_generation,
	bump_bootstrap_generation,
	bump_permission_version,
	forget_user_bootstrap,
	initialize_bootstrap_generation,
)

BOOTSTRAP_GENERATION_KEY = "platform_core:shell:bootstrap_generation"


class TestBootstrapCache(IntegrationTestCase):
	def test_native_navigation_runs_once_per_generation_and_language(self):
		bump_permission_version()
		user = frappe.session.user
		with (
			patch.object(frappe.local, "lang", "en"),
			patch.object(SidebarContext, "for_modules", wraps=SidebarContext.for_modules) as build,
		):
			first = get_bootstrap(user)
			self.assertEqual(get_bootstrap(user), first)
			build.assert_called_once()

			frappe.local.lang = "tr"
			self.assertEqual(get_bootstrap(user)["user"]["language"], "tr")
			self.assertEqual(build.call_count, 2)
			frappe.local.lang = "en"
			self.assertEqual(get_bootstrap(user), first)
			self.assertEqual(build.call_count, 2)

			version = bump_permission_version()
			self.assertEqual(get_bootstrap(user)["perm_version"], version)
			self.assertEqual(build.call_count, 3)

	def real_bootstrap_keys(self, user: str) -> list:
		return frappe.cache.get_keys("platform_core:shell:bootstrap:", user=user)

	def bootstrap_during(self, interleave):
		user = frappe.session.user
		forget_user_bootstrap(user)
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_GENERATION_KEY, user=user)
		self.addCleanup(forget_user_bootstrap, user)
		payload = {"user": user}

		def build(*args):
			interleave()
			return payload

		with patch.object(bootstrap, "_build_bootstrap", side_effect=build) as builder:
			self.assertEqual(get_bootstrap(user), payload)
		builder.assert_called_once()

	def test_logout_during_bootstrap_build_removes_late_write(self):
		user = frappe.session.user
		self.bootstrap_during(lambda: forget_user_bootstrap(user))
		self.assertEqual(self.real_bootstrap_keys(user), [])

	def test_other_worker_logout_during_build_ignores_local_generation(self):
		user = frappe.session.user

		def other_worker_logout():
			key = frappe.cache.make_key(BOOTSTRAP_GENERATION_KEY, user=user)
			old_generation = bootstrap_generation(user)
			forget_user_bootstrap(user)
			# Another worker shares Redis but cannot replace this request's local value.
			frappe.local.cache[key] = old_generation

		self.bootstrap_during(other_worker_logout)
		self.assertEqual(self.real_bootstrap_keys(user), [])

	def test_logout_does_not_run_redis_keys(self):
		# KEYS walks every key of every site on the shared Redis and blocks it (AJA-3292).
		user = frappe.session.user
		self.bootstrap_during(lambda: None)
		self.assertTrue(self.real_bootstrap_keys(user))

		with patch.object(frappe.cache, "keys", wraps=frappe.cache.keys) as keys:
			forget_user_bootstrap(user)

		keys.assert_not_called()
		self.assertEqual(self.real_bootstrap_keys(user), [])

	def test_generation_eviction_during_bootstrap_build_removes_late_write(self):
		user = frappe.session.user
		self.bootstrap_during(lambda: frappe.cache.delete_value(BOOTSTRAP_GENERATION_KEY, user=user))
		self.assertEqual(self.real_bootstrap_keys(user), [])

	def test_logout_preserves_another_users_bootstrap(self):
		user = frappe.session.user
		other_user = "bootstrap-cache-neighbour@example.test"
		key = "platform_core:shell:bootstrap:v2:neighbour"
		payload = {"user": other_user}
		frappe.cache.set_value(key, payload, user=other_user, expires_in_sec=60)
		self.addCleanup(frappe.cache.delete_value, key, user=other_user)

		self.bootstrap_during(lambda: forget_user_bootstrap(user))

		self.assertEqual(self.real_bootstrap_keys(user), [])
		self.assertEqual(
			frappe.cache.get_value(key, user=other_user, expires=True, use_local_cache=False), payload
		)

	def test_generation_initialization_preserves_existing_value(self):
		user = frappe.session.user
		frappe.cache.delete_value(BOOTSTRAP_GENERATION_KEY, user=user)
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_GENERATION_KEY, user=user)
		generation = initialize_bootstrap_generation(user)
		self.assertIsNotNone(generation)
		key = frappe.cache.make_key(BOOTSTRAP_GENERATION_KEY, user=user)
		self.assertEqual(frappe.cache.get(key), generation.encode("ascii"))
		self.assertEqual(bootstrap_generation(user), generation)
		self.assertIsNone(initialize_bootstrap_generation(user))
		self.assertEqual(bootstrap_generation(user), generation)

	def test_generation_bump_stores_plain_text(self):
		user = frappe.session.user
		self.addCleanup(frappe.cache.delete_value, BOOTSTRAP_GENERATION_KEY, user=user)
		generation = bump_bootstrap_generation(user)
		key = frappe.cache.make_key(BOOTSTRAP_GENERATION_KEY, user=user)
		self.assertEqual(frappe.cache.get(key), generation.encode("ascii"))
		self.assertEqual(bootstrap_generation(user), generation)

	def test_logout_logs_failed_generation_write_and_clears_payloads(self):
		user = frappe.session.user
		for error in (RedisConnectionError, RedisTimeoutError):
			with self.subTest(error=error):
				self.bootstrap_during(lambda: None)
				self.assertTrue(self.real_bootstrap_keys(user))

				with (
					patch.object(frappe.cache, "set", side_effect=error),
					patch.object(frappe, "log_error") as log_error,
				):
					forget_user_bootstrap(user)

				log_error.assert_called_once_with(
					title="Panel cache generation update failed",
					message="Redis could not store the new panel cache generation.",
				)
				self.assertEqual(self.real_bootstrap_keys(user), [])
				self.assertIsNone(bootstrap_generation(user))

	def test_logout_timeout_during_build_removes_late_write(self):
		user = frappe.session.user

		def logout():
			with (
				patch.object(frappe.cache, "set", side_effect=RedisTimeoutError),
				patch.object(frappe, "log_error"),
			):
				forget_user_bootstrap(user)

		self.bootstrap_during(logout)
		self.assertEqual(self.real_bootstrap_keys(user), [])

	def test_generation_read_and_initialization_tolerate_timeout(self):
		user = frappe.session.user
		with patch.object(frappe.cache, "get", side_effect=RedisTimeoutError):
			self.assertIsNone(bootstrap_generation(user))
		with patch.object(frappe.cache, "set", side_effect=RedisTimeoutError):
			self.assertIsNone(initialize_bootstrap_generation(user))

	def test_bootstrap_cache_hit_skips_build(self):
		user = frappe.session.user
		self.bootstrap_during(lambda: None)
		keys = self.real_bootstrap_keys(user)
		self.assertEqual(len(keys), 1)
		frappe.local.cache.pop(keys[0], None)
		with patch.object(bootstrap, "_build_bootstrap") as builder:
			self.assertEqual(get_bootstrap(user), {"user": user})
		builder.assert_not_called()
