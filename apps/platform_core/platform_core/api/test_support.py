# SPDX-License-Identifier: MIT
"""Access checks for customer support endpoints."""

from platform_core.tests.test_cc_p233 import SupportFixture


class SupportAccessTests(SupportFixture):
	def test_create_ticket_guest_denied(self):
		self.frappe.session.user = "Guest"
		with self.assertRaises(PermissionError):
			self.api.create_ticket(**self.body)
		self.assertFalse(self.helpdesk.tickets)

	def test_list_tickets_guest_denied(self):
		self.frappe.session.user = "Guest"
		with self.assertRaises(PermissionError):
			self.api.list_tickets()

	def test_create_ticket_foreign_data_denied(self):
		self.frappe.session.user = "outside@example.test"
		self.frappe.db.exists.return_value = None
		with self.assertRaises(PermissionError):
			self.api.create_ticket(**self.body)
		self.assertFalse(self.helpdesk.tickets)

	def test_list_tickets_foreign_data_denied(self):
		self.api.create_ticket(**self.body)
		self.frappe.session.user = "outside@example.test"
		self.frappe.conf["keycloak_organization_id"] = "company-b"
		self.assertEqual(self.api.list_tickets(), [])

	def test_helpdesk_permissions_required(self):
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.api.create_ticket(**self.body)
		with self.assertRaises(PermissionError):
			self.api.list_tickets()
		self.assertFalse(self.helpdesk.tickets)
