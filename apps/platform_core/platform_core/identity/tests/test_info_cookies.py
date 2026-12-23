# SPDX-License-Identifier: MIT
"""The framework's five info cookies do not leave the tenant site (AJA-5430).

After sign-in the framework writes five readable info cookies next to "sid". The set is
typical of the framework, so it shows what the site runs on, and it carries personal data.
The panel does not read any of them: it gets the user from the bootstrap API. The test keeps
only the SHA-256 hashes of the lowercase cookie names, as the white label rule asks.
"""

import hashlib

import frappe
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity import info_cookies, provider_setup
from platform_core.identity.tests import helpers as h

INFO_COOKIE_HASHES = frozenset(
	{
		"d93deba951d962b523b505426e124f44b02b1208f0597b5084f66ae8e57c24a4",
		"4f5b8bde50bc8e1ccb8ccc54543bab4921826e598abb413fa00f188a80c56c4d",
		"f89d6b6960453241bc5b09b4d0d8ad86d53769e051473350c2bf94e39077967b",
		"922c8fa3bd2234a2e45645d3d9ef19cd8312ff28c6e4f95185e8c06d776ab065",
		"3f62a02e4d864992ab6da41cde176970412777c0dad5fa34abe5416f7b6206df",
	}
)
HOOK = "platform_core.identity.info_cookies.drop_info_cookies"


def name_hash(name: str) -> str:
	return hashlib.sha256(name.strip().lower().encode("utf-8")).hexdigest()


def cookie_names(response) -> list[str]:
	return [header.split("=", 1)[0].strip() for header in response.headers.getlist("Set-Cookie")]


class TestInfoCookies(FrappeAPITestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.settings = h.SiteSettings().__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		h.ensure_user(h.AYSE)
		h.refresh()
		cls.patcher = h.jwks_patch()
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

	def assert_no_info_cookie(self, response):
		leaked = [name for name in cookie_names(response) if name_hash(name) in INFO_COOKIE_HASHES]
		# The names are not printed: the message gives only how many leaked.
		self.assertEqual(len(leaked), 0, f"{len(leaked)} info cookie(s) in Set-Cookie")

	def test_the_hash_list_has_the_five_names(self):
		self.assertEqual(len(INFO_COOKIE_HASHES), 5)
		self.assertEqual(info_cookies.INFO_COOKIE_HASHES, INFO_COOKIE_HASHES)

	def test_hook_is_wired(self):
		self.assertIn(HOOK, frappe.get_hooks("after_request"))

	def test_sign_in_answer_carries_sid_and_no_info_cookie(self):
		response = h.login_with_keycloak(self.client, h.userinfo("sub-ayse", h.AYSE))
		self.assertIn(response.status_code, (200, 302, 303), response.data[:300])
		self.assertIn("sid", cookie_names(response))
		self.assert_no_info_cookie(response)
		self.assertEqual(h.logged_user(self.client), h.AYSE)

	def test_later_answers_and_sign_out_carry_no_info_cookie(self):
		h.login_with_keycloak(self.client, h.userinfo("sub-ayse", h.AYSE))
		response = h.request(self.client.get, "/panel")
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assert_no_info_cookie(response)
		response = h.request(
			self.client.post, "/api/method/platform_core.api.auth.logout", headers=h.csrf_headers(self.client)
		)
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertIn("sid", cookie_names(response))
		self.assert_no_info_cookie(response)
		self.assertEqual(h.logged_user(self.client), "Guest")
