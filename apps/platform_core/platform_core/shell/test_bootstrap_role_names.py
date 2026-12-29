# SPDX-License-Identifier: MIT
"""The bootstrap names the roles, so the panel shows no technical prefix on the permission pages."""

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.shell.bootstrap import compact_bootstrap, get_bootstrap, role_names
from platform_core.shell.cache import bump_permission_version

TECHNICAL_PREFIXES = ("ERB ", "PLT ", "TRL ")


class TestBootstrapRoleNames(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		bump_permission_version()
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)

	def test_a_permission_administrator_gets_every_role_without_a_technical_prefix(self):
		for language, expected_name in (("en", "AI Manager"), ("tr", "Yapay Zekâ Yöneticisi")):
			with self.subTest(language=language):
				frappe.local.lang = language
				names = role_names(["Tenant Admin"])
				self.assertEqual(set(names), set(frappe.get_all("Role", pluck="name")))
				self.assertEqual(names["PLT AI Manager"], expected_name)
				self.assertEqual([name for name in names.values() if name.startswith(TECHNICAL_PREFIXES)], [])

	def test_no_english_role_name_belongs_to_two_roles(self):
		frappe.local.lang = "en"
		names = role_names(["System Manager"])
		self.assertEqual(len(set(names.values())), len(names))

	def test_other_users_get_only_the_names_of_their_own_roles(self):
		frappe.local.lang = "en"
		self.assertEqual(
			role_names(["Employee", "PLT AI Manager"]),
			{"Employee": "Employee", "PLT AI Manager": "AI Manager"},
		)

	def test_the_bootstrap_carries_the_names_and_the_short_response_does_not(self):
		frappe.local.lang = "en"
		payload = get_bootstrap(frappe.session.user)
		self.assertEqual(payload["role_names"]["PLT AI Manager"], "AI Manager")
		self.assertNotIn("role_names", compact_bootstrap(payload))
