# SPDX-License-Identifier: AGPL-3.0
"""Exercise permission failures without a live mailbox or a Frappe site."""

import sys
import unittest
from importlib.util import find_spec, module_from_spec
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

ADMIN = "manager@example.test"
PERSON = "person@example.test"
ADDRESS = "mailbox@example.test"


class TestPermissions(unittest.TestCase):
	def setUp(self):
		self.frappe = Mock()
		self.frappe._ = str
		self.frappe.whitelist = lambda **options: lambda method: method
		self.frappe.STANDARD_USERS = ("Guest", "Administrator")
		self.frappe.session.user = ADMIN
		self.frappe.conf = {}
		self.frappe.utils.sbool.side_effect = bool
		self.frappe.get_installed_apps.return_value = ["suite"]
		self.frappe.get_roles.return_value = ["Suite User"]
		self.frappe.PermissionError = PermissionError
		self.frappe.throw.side_effect = PermissionError
		self.frappe.has_permission.return_value = True
		self.frappe.db.get_value.side_effect = [
			SimpleNamespace(name=PERSON, first_name="A", last_name="B"),
			None,
		]
		self.request = self.frappe.new_doc.return_value
		self.request.account = ADDRESS
		modules = {
			"frappe": self.frappe,
			"platform_core.identity": Mock(),
			"suite.suite_core.storage": Mock(),
		}
		modules["frappe.installer"] = Mock()
		modules["frappe.utils.synchronization"] = MagicMock()
		self.enterContext(patch.dict(sys.modules, modules))
		for name in ("gate", "mailbox"):
			spec = find_spec(f"suite_modules.{name}")
			module = module_from_spec(spec)
			spec.loader.exec_module(module)
			setattr(self, name, module)

	def test_no_suite_role_returns_no_products(self):
		self.frappe.get_roles.return_value = []
		self.assertEqual(self.gate.list_products(), [])

	def test_role_alone_cannot_read_products_without_access_to_self(self):
		self.frappe.get_doc.return_value.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.gate.list_products()
		self.frappe.get_doc.assert_called_once_with("User", ADMIN)
		self.frappe.get_doc.return_value.check_permission.assert_called_once_with("read")

	def test_no_access_to_settings_denies_changes_before_writing(self):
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

	def test_no_user_permission_stops_before_the_mailbox_request(self):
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
