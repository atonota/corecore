"""G-63: the bootstrap carries the tenant brand of the current site (AJA-6421).

G-97 part 1 (AJA-2536) moved the write permission to the "Tenant Admin" role
and made the logo point at a public file record of this site.
"""

import json
from unittest.mock import patch

import frappe
from frappe.client import save as save_through_the_client
from frappe.tests import IntegrationTestCase

from platform_core.shell.bootstrap import compact_bootstrap, get_bootstrap
from platform_core.shell.branding import DEFAULT_BRANDING, read_branding, safe_logo
from platform_core.shell.cache import bump_permission_version
from platform_core.shell.tenant_settings_setup import ensure as seed_tenant_records
from platform_core.tests.test_shell_contract import SCHEMA_FILE, matches

DOCTYPE = "PLT Tenant Branding"
LOGO = "/files/sample-tenant-logo.png"
COLOR = "#0a7d5a"
TENANT_ADMIN = "branding.tenant.admin@example.test"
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
		user = frappe.get_doc("User", email)
		user.set("roles", [{"role": role}])
		user.save()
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
	user.insert()


def ensure_public_file(address: str) -> None:
	"""The brand record accepts a logo only when a public file record of this site carries it."""
	if frappe.db.exists("File", {"file_url": address, "is_private": 0, "is_folder": 0}):
		return
	frappe.get_doc(
		doctype="File",
		file_name=address.rsplit("/", 1)[-1],
		file_url=address,
		is_private=0,
		is_folder=0,
		folder="Home",
	).db_insert()


def save_branding(**values) -> None:
	doc = frappe.get_doc(DOCTYPE)
	doc.update({"logo": None, "primary_color": None, "accent_color": None, **values})
	doc.save()


class TestBootstrapBranding(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.components = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
		ensure_public_file(LOGO)
		save_branding()
		bump_permission_version()

	def assert_contract(self, branding):
		self.assertTrue(matches(branding, self.components["Branding"], self.components), branding)

	def test_undefined_brand_returns_the_default_without_an_error(self):
		branding = get_bootstrap(frappe.session.user)["branding"]
		self.assertEqual(branding, {"logo_url": None, "primary_color": None})
		self.assertEqual(branding, DEFAULT_BRANDING)
		self.assert_contract(branding)

	def test_setup_on_a_site_without_a_brand_keeps_the_product_default(self):
		# A fresh site has no brand row at all. The install and migrate hook then seeds the record.
		frappe.db.delete("Singles", {"doctype": DOCTYPE})
		seed_tenant_records()
		bump_permission_version()
		stored = frappe.db.get_singles_dict(DOCTYPE)
		# The REST save request compares this timestamp, so the seeded record carries it.
		self.assertTrue(stored.get("modified"))
		for field in ("logo", "primary_color", "accent_color"):
			with self.subTest(field=field):
				self.assertFalse(stored.get(field))
		branding = get_bootstrap(frappe.session.user)["branding"]
		self.assertIsNone(branding["primary_color"])
		self.assertEqual(branding, DEFAULT_BRANDING)
		self.assert_contract(branding)

	def test_setup_keeps_the_brand_the_tenant_saved(self):
		save_branding(logo=LOGO, primary_color=COLOR)
		seed_tenant_records()
		self.assertEqual(read_branding(), {"logo_url": LOGO, "primary_color": COLOR})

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

	def test_tenant_admin_saves_the_brand_and_other_users_are_refused(self):
		ensure_user(TENANT_ADMIN, "Tenant Admin")
		ensure_user(MANAGER, "System Manager")
		ensure_user(EMPLOYEE, "Desk User")
		self.assertNotIn("Tenant Admin", frappe.get_roles(MANAGER))
		self.assertNotIn("Tenant Admin", frappe.get_roles(EMPLOYEE))

		self.save_as(TENANT_ADMIN, logo=LOGO, primary_color=COLOR)
		self.assertEqual(read_branding(), {"logo_url": LOGO, "primary_color": COLOR})

		for user in (MANAGER, EMPLOYEE, "Guest"):
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				self.save_as(user, logo=None, primary_color="#ff0000")
		# The refused requests change nothing.
		self.assertEqual(read_branding(), {"logo_url": LOGO, "primary_color": COLOR})

	def test_brand_record_is_single_and_only_the_tenant_admin_role_writes_it(self):
		meta = frappe.get_meta(DOCTYPE)
		self.assertTrue(meta.issingle)
		# The setup hook grants the role through a custom permission row, not through the type file.
		writers = {row.role for row in meta.permissions if row.write}
		writers.update(
			frappe.get_all("Custom DocPerm", filters={"parent": DOCTYPE, "write": 1}, pluck="role", limit=20)
		)
		self.assertEqual(writers, {"Tenant Admin"})
		for field in meta.fields:
			self.assertTrue(field.description, field.fieldname)
