"""G-63: the bootstrap carries the tenant brand of the current site (AJA-6421)."""

import json

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.shell.bootstrap import compact_bootstrap, get_bootstrap
from platform_core.shell.branding import DEFAULT_BRANDING, read_branding
from platform_core.shell.cache import bump_permission_version
from platform_core.tests.test_shell_contract import SCHEMA_FILE, matches

DOCTYPE = "PLT Tenant Branding"
LOGO = "/files/sample-tenant-logo.png"
COLOR = "#0a7d5a"


def save_branding(**values) -> None:
	doc = frappe.get_doc(DOCTYPE)
	doc.update({"logo": None, "primary_color": None, **values})
	doc.save()


class TestBootstrapBranding(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.components = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
		save_branding()
		bump_permission_version()

	def assert_contract(self, branding):
		self.assertTrue(matches(branding, self.components["Branding"], self.components), branding)

	def test_undefined_brand_returns_the_default_without_an_error(self):
		branding = get_bootstrap(frappe.session.user)["branding"]
		self.assertEqual(branding, {"logo_url": None, "primary_color": None})
		self.assertEqual(branding, DEFAULT_BRANDING)
		self.assert_contract(branding)

	def test_defined_brand_returns_the_logo_address_and_the_primary_color(self):
		save_branding(logo=LOGO, primary_color=COLOR)
		branding = get_bootstrap(frappe.session.user)["branding"]
		self.assertEqual(branding, {"logo_url": LOGO, "primary_color": COLOR})
		self.assert_contract(branding)

	def test_color_is_returned_in_lower_case(self):
		save_branding(primary_color="#0A7D5A")
		self.assertEqual(get_bootstrap(frappe.session.user)["branding"]["primary_color"], COLOR)

	def test_brand_change_replaces_the_cached_bootstrap(self):
		user = frappe.session.user
		first = get_bootstrap(user)
		self.assertIsNone(first["branding"]["primary_color"])
		save_branding(primary_color=COLOR)
		# The save retires cached responses after its commit. The test runner never commits.
		frappe.db.after_commit.run()
		second = get_bootstrap(user)
		self.assertEqual(second["branding"]["primary_color"], COLOR)
		self.assertNotEqual(second["meta_hash"], first["meta_hash"])

	def test_unsafe_logo_address_is_refused_on_save(self):
		for logo in (
			"https://other-tenant.example.test/files/logo.png",
			"//other-tenant.example.test/files/logo.png",
			"javascript:alert(1)",
			"/private/files/logo.png",
			"/files/../private/files/logo.png",
			"/files/logo.png\\x",
			"/files/logo.png\n",
		):
			with self.subTest(logo=logo), self.assertRaises(frappe.ValidationError):
				save_branding(logo=logo)

	def test_invalid_color_is_refused_on_save(self):
		for color in ("red", "#fff", "#12345g", "rgb(0,0,0)", "#0a7d5a;background:url(x)"):
			with self.subTest(color=color), self.assertRaises(frappe.ValidationError):
				save_branding(primary_color=color)

	def test_unsafe_stored_values_fall_back_to_the_default(self):
		# A direct database write skips the save checks. The response still stays safe.
		frappe.db.set_single_value(
			DOCTYPE,
			{"logo": "https://other-tenant.example.test/logo.png", "primary_color": "url(x)"},
		)
		bump_permission_version()
		self.assertEqual(read_branding(), DEFAULT_BRANDING)
		self.assertEqual(get_bootstrap(frappe.session.user)["branding"], DEFAULT_BRANDING)

	def test_short_response_keeps_the_brand(self):
		save_branding(logo=LOGO, primary_color=COLOR)
		payload = get_bootstrap(frappe.session.user)
		self.assertEqual(compact_bootstrap(payload)["branding"], payload["branding"])

	def test_only_a_system_manager_can_change_the_brand(self):
		meta = frappe.get_meta(DOCTYPE)
		self.assertTrue(meta.issingle)
		writers = {row.role for row in meta.permissions if row.write}
		self.assertEqual(writers, {"System Manager"})
		for field in meta.fields:
			self.assertTrue(field.description, field.fieldname)
