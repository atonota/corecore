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


class PermissionTestCase(unittest.TestCase):
	def setUp(self):
		self.frappe = Mock()
		self.frappe._ = str

		def whitelist(*, methods, allow_guest=False):
			def register(method):
				method.allow_guest = allow_guest
				return method

			return register

		self.frappe.whitelist = whitelist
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
