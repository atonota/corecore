# SPDX-License-Identifier: MIT
"""HTTP access checks for the active membership list (CC-P183).

A guest never reaches the endpoint. A signed-in user without the `System Manager` role gets 403 and
no membership. The endpoint only reads.
"""

import frappe
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity.tests import helpers as h

ENDPOINT = "/api/method/platform_core.identity.enterprise_sync.active_memberships"


class TestActiveMembershipsAccess(FrappeAPITestCase):
	def assert_denied(self, *, signed_in):
		with h.SiteSettings(), h.jwks_patch():
			client = h.new_client()
			if signed_in:
				h.login_with_keycloak(client, h.userinfo("sub-ayse", h.AYSE))
				self.assertEqual(h.logged_user(client), h.AYSE)
			response = h.request(client.get, ENDPOINT)
		self.assertEqual(response.status_code, 403)
		self.assertEqual(response.json.get("exc_type"), "PermissionError")
		self.assertNotIn("members", response.json.get("message") or {})

	def setUp(self):
		super().setUp()
		h.clear_links()
		h.ensure_user(h.AYSE)
		frappe.set_user("Administrator")
		h.refresh()

	def test_active_memberships_guest_denied(self):
		self.assert_denied(signed_in=False)

	def test_active_memberships_foreign_data_denied(self):
		self.assert_denied(signed_in=True)
