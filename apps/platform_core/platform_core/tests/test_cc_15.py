# SPDX-License-Identifier: MIT
"""A private file requested by its direct address, as one member (CC-15).

The restore drill calls `request_private_file` on the source and the restored site.
These tests run it on a test site through `dev/bin/test`, with Frappe's own File permission.
The file is shared with one member only. The data is made up for the test.
"""

import hashlib

import frappe
from frappe.share import add_docshare
from frappe.tests import IntegrationTestCase

from platform_core.access.restored_file import request_private_file

CONTENT = b"CC-15 test file\n"


class RestoredFileRequestTest(IntegrationTestCase):
	def setUp(self):
		self.members = []
		for role in ("reader", "outsider"):
			email = f"cc15-{role}-{frappe.generate_hash(length=8)}@example.com"
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": f"CC-15 {role}", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
			self.members.append(email)
		self.reader, self.outsider = self.members
		self.file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"cc15-{frappe.generate_hash(length=8)}.txt",
				"is_private": 1,
				"content": CONTENT,
			}
		).insert(ignore_permissions=True)
		add_docshare("File", self.file.name, user=self.reader, read=1, flags={"ignore_share_permission": 1})

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.delete_doc("File", self.file.name, force=True, ignore_permissions=True)
		for email in self.members:
			frappe.delete_doc("User", email, force=True, ignore_permissions=True)

	def test_cc_15_a_permitted_member_gets_the_same_bytes(self):
		answer = request_private_file(self.file.file_url, self.reader)
		self.assertEqual(answer, {"allowed": True, "sha256": hashlib.sha256(CONTENT).hexdigest()})
		self.assertEqual(frappe.session.user, "Administrator")

	def test_cc_15_b_member_without_read_permission_is_refused(self):
		self.assertEqual(request_private_file(self.file.file_url, self.outsider), {"allowed": False})
		self.assertEqual(request_private_file(self.file.file_url, "Guest"), {"allowed": False})
		self.assertEqual(frappe.session.user, "Administrator")

	def test_only_private_addresses_and_members_are_accepted(self):
		for file_url, user in (
			("/files/x.txt", self.reader),
			(self.file.file_url, "Administrator"),
			(self.file.file_url, "nobody-cc15@example.com"),
		):
			with self.subTest(file_url=file_url, user=user), self.assertRaises(frappe.ValidationError):
				request_private_file(file_url, user)
