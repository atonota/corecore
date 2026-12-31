# SPDX-License-Identifier: AGPL-3.0
"""Check account access and data preservation without creating a real mailbox."""

from types import SimpleNamespace

from suite_modules.tests.permission_case import ADDRESS, PERSON, PermissionTestCase


class TestMailboxAccess(PermissionTestCase):
	def test_open_mailbox_guest_denied(self):
		self.frappe.session.user = "Guest"
		self.frappe.only_for.side_effect = PermissionError
		self.assertFalse(self.mailbox.open_mailbox.allow_guest)
		with self.assertRaises(PermissionError):
			self.mailbox.open_mailbox(PERSON, ADDRESS)
		self.frappe.only_for.assert_called_once_with("System Manager")
		self.frappe.db.get_value.assert_not_called()
		self.frappe.new_doc.assert_not_called()

	def test_existing_backup_address_survives_mailbox_creation(self):
		backup = "recovery@example.test"
		self.frappe.db.get_value.side_effect = [
			SimpleNamespace(name=PERSON, first_name="A", last_name="B"),
			SimpleNamespace(username="", backup_email=backup),
		]
		self.mailbox.open_mailbox(PERSON, ADDRESS)
		self.frappe.db.get_value.assert_called_with(
			"User Settings", {"user": PERSON}, ["username", "backup_email"], as_dict=True, for_update=True
		)
		self.assertEqual(self.request.update.call_args.args[0]["backup_email"], backup)
		self.assertEqual(self.request.suite_user, PERSON)
		self.assertNotEqual(self.request.suite_user, self.frappe.session.user)

	def test_open_mailbox_foreign_data_denied(self):
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.mailbox.open_mailbox(PERSON, ADDRESS)
		self.frappe.only_for.assert_called_once_with("System Manager")
		self.frappe.has_permission.assert_called_once_with("User", "write", doc=PERSON)
		self.frappe.new_doc.assert_not_called()

	def test_no_write_permission_stops_before_provisioning(self):
		self.request.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.mailbox.open_mailbox(PERSON, ADDRESS)
		self.request.create_account.assert_not_called()

	def test_link_only_at_creation_and_keep_document_permissions(self):
		def link(first, last, password):
			self.assertEqual(self.request.suite_user, PERSON)
			self.assertTrue(password)

		self.request.create_account.side_effect = link
		self.assertEqual(self.mailbox.open_mailbox(PERSON, ADDRESS), {"user": PERSON, "address": ADDRESS})
		self.request.update.assert_called_once_with({"account": ADDRESS, "send_invite": 0, "is_verified": 1})
		self.request.insert.assert_called_once_with()
		self.request.check_permission.assert_called_once_with("write")
		self.request.save.assert_called_once_with()
		self.request.create_account.assert_called_once()
