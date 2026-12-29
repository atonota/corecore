# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe.tests import IntegrationTestCase

PEOPLE = ("yeni.uye@example.test", "eski.uye@example.test")


class TestPeople(IntegrationTestCase):
	def person(self, email: str, **values):
		return frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "Deneme", "send_welcome_email": 0, **values}
		).insert(ignore_permissions=True)

	def test_a_new_person_gets_no_suite_role_and_no_desk(self):
		user = self.person(PEOPLE[0])
		self.assertEqual(user.user_type, "Website User")
		self.assertNotIn("Suite User", frappe.get_roles(user.name))

	def test_an_administrator_can_give_the_suite_role_at_once(self):
		user = self.person("uye.rol@example.test", roles=[{"role": "Suite User"}])
		self.assertIn("Suite User", frappe.get_roles(user.name))
		self.assertTrue(frappe.db.exists("Drive Root", {"user": user.name}))

	def test_a_person_from_before_suite_can_be_disabled_and_enabled(self):
		user = self.person(PEOPLE[1])
		frappe.db.delete("Drive Root", {"user": user.name})
		user = frappe.get_doc("User", user.name)
		user.enabled = 0
		user.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("User", user.name, "enabled"), 0)
		user = frappe.get_doc("User", user.name)
		user.enabled = 1
		user.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("User", user.name, "enabled"), 1)

	def test_a_person_who_came_back_can_be_disabled_and_enabled(self):
		first = self.person("donen.uye@example.test")
		old = frappe.db.get_value("Drive Root", {"user": first.name})
		frappe.delete_doc("User", first.name, ignore_permissions=True, force=True)
		self.person(first.name)
		for enabled, state in ((0, "Archived"), (1, "Active")):
			user = frappe.get_doc("User", first.name)
			user.enabled = enabled
			user.save(ignore_permissions=True)
			new = frappe.db.get_value("Drive Root", {"user": first.name, "name": ["!=", old]}, "state")
			self.assertEqual(new, state)
			self.assertEqual(frappe.db.get_value("Drive Root", old, "state"), "Archived")

	def test_the_core_answers_for_its_own_sign_in_methods(self):
		for name in (
			"core.doctype.user.user.update_password",
			"www.login.login_via_key",
			"www.login.send_login_link",
		):
			with self.subTest(name):
				self.assertTrue(
					frappe.override_whitelisted_method(f"frappe.{name}").startswith("platform_core.")
				)
