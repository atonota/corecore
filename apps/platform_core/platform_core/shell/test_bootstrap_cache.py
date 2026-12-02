"""Verify bootstrap caching respects the active session and permission generation."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.shell import bootstrap
from platform_core.shell.bootstrap import SidebarContext, get_bootstrap
from platform_core.shell.cache import bump_permission_version, forget_user_bootstrap

GENERATION_KEY = "platform_core:shell:bootstrap_generation"
BOOTSTRAP_NAMESPACE = "platform_core:shell:bootstrap:"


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

	def setUp(self):
		super().setUp()
		user = frappe.session.user
		forget_user_bootstrap(user)
		frappe.cache.delete_value(GENERATION_KEY, user=user)
		self.addCleanup(frappe.cache.delete_value, GENERATION_KEY, user=user)
		self.addCleanup(frappe.cache.delete_keys, f"user:{user}:{BOOTSTRAP_NAMESPACE}")

	def assert_no_bootstrap_after(self, invalidate):
		user = frappe.session.user
		payload = {"user": user}

		def build(*args):
			invalidate(user)
			return payload

		with patch.object(bootstrap, "_build_bootstrap", side_effect=build):
			self.assertEqual(get_bootstrap(user), payload)

		self.assertEqual(frappe.cache.get_keys(f"user:{user}:{BOOTSTRAP_NAMESPACE}"), [])

	def test_logout_during_build_leaves_no_bootstrap(self):
		self.assert_no_bootstrap_after(forget_user_bootstrap)

	def test_other_worker_logout_during_build_leaves_no_bootstrap(self):
		def logout(user):
			# Both workers share Redis but each has a separate request cache.
			with patch.object(frappe.local, "cache", {}):
				forget_user_bootstrap(user)

		self.assert_no_bootstrap_after(logout)

	def test_generation_deleted_during_build_leaves_no_bootstrap(self):
		def delete_generation(user):
			with patch.object(frappe.local, "cache", {}):
				frappe.cache.delete_value(GENERATION_KEY, user=user)

		self.assert_no_bootstrap_after(delete_generation)

	def test_logout_preserves_another_users_bootstrap(self):
		other_user = "bootstrap-cache-neighbour@example.test"
		key = f"{BOOTSTRAP_NAMESPACE}v2:neighbour"
		payload = {"user": other_user}
		frappe.cache.set_value(key, payload, user=other_user, expires_in_sec=60)
		self.addCleanup(frappe.cache.delete_value, key, user=other_user)

		self.assert_no_bootstrap_after(forget_user_bootstrap)

		self.assertEqual(
			frappe.cache.get_value(key, user=other_user, expires=True, use_local_cache=False), payload
		)

	def test_bootstrap_reuses_payload_without_logout(self):
		user = frappe.session.user
		payload = {"user": user}
		with patch.object(bootstrap, "_build_bootstrap", return_value=payload) as build:
			self.assertEqual(get_bootstrap(user), payload)
			# A second request has no copy of the payload in its local cache.
			with patch.object(frappe.local, "cache", {}):
				self.assertEqual(get_bootstrap(user), payload)
			build.assert_called_once()
