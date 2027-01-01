# SPDX-License-Identifier: AGPL-3.0
"""Check product visibility and site settings without a live site."""

from suite_modules.tests.permission_case import ADMIN, PermissionTestCase


class TestProductAccess(PermissionTestCase):
	def test_list_products_guest_denied(self):
		self.frappe.session.user = "Guest"
		self.frappe.get_roles.return_value = ["Guest"]
		self.assertFalse(self.gate.list_products.allow_guest)
		self.assertEqual(self.gate.list_products(), [])
		self.frappe.get_doc.assert_not_called()

	def test_set_product_state_guest_denied(self):
		self.frappe.session.user = "Guest"
		self.frappe.only_for.side_effect = PermissionError
		self.assertFalse(self.gate.set_product_state.allow_guest)
		with self.assertRaises(PermissionError):
			self.gate.set_product_state("drive", False)
		self.frappe.only_for.assert_called_once_with("System Manager")
		self.frappe.get_site_config.assert_not_called()

	def test_no_suite_role_returns_no_products(self):
		self.frappe.get_roles.return_value = []
		self.assertEqual(self.gate.list_products(), [])

	def test_list_products_foreign_data_denied(self):
		self.frappe.get_doc.return_value.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.gate.list_products()
		self.frappe.get_doc.assert_called_once_with("User", ADMIN)
		self.frappe.get_doc.return_value.check_permission.assert_called_once_with("read")

	def test_set_product_state_foreign_data_denied(self):
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.gate.set_product_state("drive", False)
		self.frappe.only_for.assert_called_once_with("System Manager")
		self.frappe.has_permission.assert_called_once_with("System Settings", "write")

	def test_a_malformed_setting_never_reopens_unrelated_products(self):
		for stored in ({"drive": True}, ["drive", {}], "drive"):
			with self.subTest(stored=stored):
				config = {self.gate.CLOSED_KEY: stored}
				self.frappe.conf = config.copy()
				self.frappe.get_site_config.return_value = config.copy()
				self.assertEqual(self.gate.closed_products(), set(self.gate.BY_ID))
				self.assertEqual(self.gate.set_product_state("mail", False), sorted(self.gate.BY_ID))
				self.assertEqual(
					self.gate.set_product_state("meet", True), sorted(set(self.gate.BY_ID) - {"meet"})
				)

	def test_healthy_settings_keep_explicit_choices_separate_from_dependencies(self):
		self.frappe.get_site_config.return_value = {self.gate.CLOSED_KEY: ["drive", "sheets"]}
		self.assertEqual(self.gate.set_product_state("drive", True), ["sheets"])
		self.frappe.get_site_config.return_value = {}
		self.assertEqual(self.gate.set_product_state("mail", False), ["calendar", "mail"])
