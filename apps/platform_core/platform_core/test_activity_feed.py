# SPDX-License-Identifier: MIT
"""The endpoint must reject a guest or a reader without access before querying events."""

import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch


class ActivityFeedRefusalTests(unittest.TestCase):
	def setUp(self):
		self.site = ModuleType("frappe")
		self.site.whitelist = lambda **options: lambda fn: fn
		self.site.local = SimpleNamespace(site="cc-p280", session=SimpleNamespace(user="Guest"))
		self.site.get_doc = Mock()
		self.site.get_all = Mock()

	def read(self):
		with patch.dict(sys.modules, {"frappe": self.site}):
			from platform_core import activity_feed

			with patch.object(activity_feed, "frappe", self.site):
				return activity_feed.list_events("ToDo", "private-record")

	def test_list_events_guest_denied(self):
		with self.assertRaises(PermissionError):
			self.read()
		self.site.get_doc.assert_not_called()
		self.site.get_all.assert_not_called()

	def test_list_events_foreign_data_denied(self):
		self.site.local.session.user = "other@example.test"
		target = self.site.get_doc.return_value
		target.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.read()
		target.check_permission.assert_called_once_with("read")
		self.site.get_all.assert_not_called()
