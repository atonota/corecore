"""G-63: the bootstrap carries the tenant brand of the current site (AJA-6421)."""

import json
from unittest.mock import patch

import frappe
from frappe.client import save as save_through_the_client
from frappe.tests import IntegrationTestCase

from platform_core.shell.bootstrap import compact_bootstrap, get_bootstrap
from platform_core.shell.branding import DEFAULT_BRANDING, read_branding, safe_logo
from platform_core.shell.cache import bump_permission_version
from platform_core.tests.test_shell_contract import SCHEMA_FILE, matches

DOCTYPE = "PLT Tenant Branding"
LOGO = "/files/sample-tenant-logo.png"
COLOR = "#0a7d5a"
MANAGER = "branding.manager@example.test"
EMPLOYEE = "branding.employee@example.test"
# The browser decodes a percent-encoded segment before it resolves the path.
ENCODED_ADDRESSES = (
	"/files/%2e%2e/private/x.png",
	"/files/%2E%2E/x.png",
	"/files/%2e./x.png",
	"/files/%252e%252e/x.png",
	"/files/a%2f..%2fb.png",
	"/files/logo%5c.png",
)


def ensure_user(email: str, role: str) -> None:
	if frappe.db.exists("User", email):
		return
	user = frappe.new_doc("User")
	user.update(
		{
			"email": email,
			"first_name": email.split("@")[0],
			"user_type": "System User",
			"enabled": 1,
			"send_welcome_email": 0,
		}
	)
	user.append("roles", {"role": role})
	user.insert(ignore_permissions=True)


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
			*ENCODED_ADDRESSES,
		):
			with self.subTest(logo=logo), self.assertRaises(frappe.ValidationError):
				save_branding(logo=logo)

	def test_percent_encoded_logo_address_is_never_returned(self):
		for logo in ENCODED_ADDRESSES:
			with self.subTest(logo=logo):
				self.assertIsNone(safe_logo(logo))
				# A direct database write skips the save checks.
				frappe.db.set_single_value(DOCTYPE, "logo", logo)
				self.assertIsNone(read_branding()["logo_url"])
				brand = {"logo_url": logo, "primary_color": None}
				self.assertFalse(matches(brand, self.components["Branding"], self.components))

	def test_response_cached_before_the_brand_existed_is_not_served(self):
		user = frappe.session.user
		with patch.object(frappe.cache, "set_value", wraps=frappe.cache.set_value) as store:
			get_bootstrap(user)
		key = next(call.args[0] for call in store.call_args_list if ":shell:bootstrap:" in call.args[0])
		self.assertIn(":shell:bootstrap:v3:", key)
		# The previous release stored responses without the brand under the v2 prefix.
		old_key = key.replace(":shell:bootstrap:v3:", ":shell:bootstrap:v2:")
		frappe.cache.set_value(old_key, {"user": {"name": user}}, user=user, expires_in_sec=60)
		self.addCleanup(frappe.cache.delete_value, old_key, user=user)
		frappe.cache.delete_value(key, user=user)
		payload = get_bootstrap(user)
		self.assertEqual(payload["branding"], DEFAULT_BRANDING)
		self.assertEqual(compact_bootstrap(payload)["branding"], DEFAULT_BRANDING)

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

	def save_as(self, user: str, **values) -> None:
		"""Save through `frappe.client.save`, the method behind the desk and REST save request."""
		record = frappe.get_doc(DOCTYPE).as_dict()
		record.update(values)
		frappe.set_user(user)
		try:
			save_through_the_client(record)
		finally:
			frappe.set_user("Administrator")

	def test_system_manager_saves_the_brand_and_other_users_are_refused(self):
		ensure_user(MANAGER, "System Manager")
		ensure_user(EMPLOYEE, "Desk User")
		self.assertNotIn("System Manager", frappe.get_roles(EMPLOYEE))

		self.save_as(MANAGER, logo=LOGO, primary_color=COLOR)
		self.assertEqual(read_branding(), {"logo_url": LOGO, "primary_color": COLOR})

		with self.assertRaises(frappe.PermissionError):
			self.save_as(EMPLOYEE, logo="/files/employee-logo.png", primary_color="#ff0000")
		with self.assertRaises(frappe.PermissionError):
			self.save_as("Guest", logo="/files/guest-logo.png", primary_color="#ff0000")
		# The refused requests change nothing.
		self.assertEqual(read_branding(), {"logo_url": LOGO, "primary_color": COLOR})

	def test_brand_record_is_single_and_only_the_system_manager_role_writes_it(self):
		meta = frappe.get_meta(DOCTYPE)
		self.assertTrue(meta.issingle)
		writers = {row.role for row in meta.permissions if row.write}
		self.assertEqual(writers, {"System Manager"})
		for field in meta.fields:
			self.assertTrue(field.description, field.fieldname)
