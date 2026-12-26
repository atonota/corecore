# SPDX-License-Identifier: MIT
"""Exercise refusal paths before reading any external registry decisions."""

import sys
import unittest
from importlib import import_module
from unittest.mock import Mock, patch

import platform_core


class ConsentPermissions(unittest.TestCase):
	def setUp(self):
		self.site = Mock(PermissionError=PermissionError)
		self.site.whitelist.return_value = lambda method: method
		self.enterContext(patch.dict(sys.modules, frappe=self.site))
		self.enterContext(patch.object(platform_core, "commercial_consent", None, create=True))
		self.api = import_module("platform_core.commercial_consent")
		self.enterContext(patch.object(self.api, "frappe", self.site))

	def test_sync_commercial_consents_guest_denied(self):
		self.site.only_for.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.api.sync_commercial_consents()
		self.site.only_for.assert_called_once_with("System Manager")
		self.site.get_list.assert_not_called()

	def test_sync_commercial_consents_foreign_data_denied(self):
		self.site.get_list.return_value = ["foreign-consent"]
		foreign = self.site.get_doc.return_value
		foreign.check_permission.side_effect = PermissionError
		with patch.object(self.api, "provider") as registry:
			with self.assertRaises(PermissionError):
				self.api.sync_commercial_consents()
			foreign.check_permission.assert_called_once_with("write")
			registry.return_value.decision.assert_not_called()
			foreign.save.assert_not_called()
