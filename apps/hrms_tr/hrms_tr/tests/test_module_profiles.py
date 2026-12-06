"""Setup step of the HRMS TR Module Profile (G-104, AJA-7177).

Written before the code. The profile lists the ERPNext modules that HRMS TR hides. It is not a
fixture, for the reason the Role Profiles are not: Frappe rewrites every file of `fixtures/` on
each migrate, and a Module Profile write queues a job that locks the profile. A setup step opens
the profile only when it is missing and leaves an existing one alone.
"""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1]
FIXTURES = APP_DIR / "fixtures"
PROFILE_FILE = APP_DIR / "module_profile.json"
SETUP_HOOK = "hrms_tr.module_profiles.ensure"
PROFILE = "HRT Modules"
# A made-up profile. The test rolls it back.
NEW_PROFILE = "HRT Deneme Modul Profili 7177"
NEW_PROFILES = [
	{"name": NEW_PROFILE, "module_profile_name": NEW_PROFILE, "block_modules": [{"module": "Stock"}]}
]


def file_profiles():
	return json.loads(PROFILE_FILE.read_text(encoding="utf-8"))


class ProfileSourceTest(unittest.TestCase):
	def test_no_fixture_file_holds_a_module_profile(self):
		for path in sorted(FIXTURES.glob("*.json")):
			rows = json.loads(path.read_text(encoding="utf-8"))
			with self.subTest(path=path.name):
				self.assertNotIn("Module Profile", {row.get("doctype") for row in rows})

	def test_the_profile_lives_in_one_file(self):
		(row,) = file_profiles()
		self.assertEqual(row["doctype"], "Module Profile")
		self.assertEqual(row["name"], PROFILE)
		self.assertEqual(row["module_profile_name"], PROFILE)
		self.assertTrue(row["block_modules"])

	def test_setup_step_runs_after_install_and_after_migrate(self):
		from hrms_tr import hooks

		self.assertIn(SETUP_HOOK, hooks.after_sync)
		self.assertIn(SETUP_HOOK, hooks.after_migrate)


try:
	import frappe
	from frappe.tests import IntegrationTestCase
except ImportError:  # pragma: no cover - the integration tests need a Frappe site.
	frappe = None
	IntegrationTestCase = unittest.TestCase


def blocked_modules(parenttype, parent):
	return set(
		frappe.get_all("Block Module", filters={"parenttype": parenttype, "parent": parent}, pluck="module")
	)


@unittest.skipIf(frappe is None, "Frappe is not installed")
class ModuleProfileSetupTest(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		from hrms_tr import module_profiles

		self.setup = module_profiles

	def tearDown(self):
		frappe.db.rollback()
		super().tearDown()

	def test_the_profile_exists_with_the_modules_of_the_file(self):
		(row,) = file_profiles()
		self.assertTrue(frappe.db.exists("Module Profile", PROFILE))
		self.assertEqual(
			blocked_modules("Module Profile", PROFILE), {module["module"] for module in row["block_modules"]}
		)

	def test_missing_profile_is_opened_without_a_lock(self):
		self.assertFalse(frappe.db.exists("Module Profile", NEW_PROFILE))
		with patch.object(self.setup, "load_profiles", return_value=NEW_PROFILES):
			self.setup.ensure()
		self.assertEqual(blocked_modules("Module Profile", NEW_PROFILE), {"Stock"})
		# The profile job runs at once and removes its lock. No lock stays for the next migrate.
		self.assertFalse(frappe.get_doc("Module Profile", NEW_PROFILE).is_locked)

	def test_existing_profile_is_left_alone(self):
		before = frappe.db.get_value("Module Profile", PROFILE, "modified")
		with (
			patch.object(frappe.model.document.Document, "save") as save,
			patch.object(frappe.model.document.Document, "insert") as insert,
		):
			self.setup.ensure()
			self.setup.ensure()
		save.assert_not_called()
		insert.assert_not_called()
		self.assertEqual(frappe.db.get_value("Module Profile", PROFILE, "modified"), before)

	def test_a_user_with_the_profile_gets_its_hidden_modules(self):
		email = f"hrt-module-{frappe.generate_hash(length=8)}@example.test"
		frappe.get_doc(
			doctype="User",
			email=email,
			first_name="Synthetic module user",
			send_welcome_email=0,
			user_type="Website User",
			role_profiles=[{"role_profile": "HRT Employee"}],
			module_profile=PROFILE,
		).insert()
		self.assertEqual(blocked_modules("User", email), blocked_modules("Module Profile", PROFILE))
		self.assertEqual(frappe.db.get_value("User", email, "user_type"), "Website User")
