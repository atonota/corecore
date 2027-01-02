# SPDX-License-Identifier: MIT
"""CC-P395 endpoints refuse a guest and a user without rights before any model call or page write.

A stand-in Frappe module replaces the site. No model provider and no Builder site is reached.
"""

import importlib
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))


class BuilderAssistantRefusalTests(unittest.TestCase):
	def setUp(self):
		site = ModuleType("frappe")
		site.whitelist = lambda **options: lambda fn: fn
		site._ = lambda text, context=None: text
		site.PermissionError = PermissionError
		site.ValidationError = ValueError
		site.DoesNotExistError = LookupError
		site.session = SimpleNamespace(user="Guest")
		site.local = SimpleNamespace(site="cc-p395", request=None)
		site.conf = {"builder_assistant_route": "builder-route"}
		site.form_dict = {}
		site.get_doc = Mock()
		site.has_permission = Mock(return_value=True)
		site.only_for = Mock()
		site.db = Mock()

		def throw(message, exc=ValueError):
			raise exc(message)

		site.throw = throw
		self.site = site
		access = ModuleType("platform_core.ai.access")

		def require_human(stage, **options):
			# Like the real check: a guest has no human session.
			if site.session.user == "Guest":
				raise PermissionError("not_human_session")

		access.require_human = Mock(side_effect=require_human)
		access.require_clean_transaction = Mock()
		errors = ModuleType("platform_core.ai.errors")
		errors.CONTEXT = "platform_core.ai"
		self.model = Mock()
		gateway_api = ModuleType("platform_core.model_gateway.api")
		gateway_api.complete = self.model
		self.bob = Mock()
		site_utils = ModuleType("frappe.utils")
		site_utils.get_url, site_utils.now = Mock(return_value="https://cc-p438.test"), Mock()
		self.modules = {
			"frappe": site,
			"frappe.utils": site_utils,
			"platform_core.ai.access": access,
			"platform_core.ai.errors": errors,
			"platform_core.ai.store": ModuleType("platform_core.ai.store"),
			"platform_core.model_gateway.api": gateway_api,
		}

	def call(self, endpoint, *args):
		with patch.dict(sys.modules, self.modules):
			sys.modules.pop("platform_core.ai.builder_assistant_api", None)
			# `from package import module` would return the copy of an earlier test.
			builder_assistant_api = importlib.import_module("platform_core.ai.builder_assistant_api")

			with patch.object(builder_assistant_api, "site_bob_call", self.bob):
				try:
					return getattr(builder_assistant_api, endpoint)(*args)
				finally:
					sys.modules.pop("platform_core.ai.builder_assistant_api", None)

	def assert_nothing_sent_or_written(self):
		self.model.assert_not_called()
		self.bob.assert_not_called()
		self.site.get_doc.return_value.insert.assert_not_called()
		self.site.get_doc.return_value.publish.assert_not_called()
		self.site.db.set_default.assert_not_called()

	def test_draft_page_guest_denied(self):
		with self.assertRaises(PermissionError):
			self.call("draft_page", "Bir sayfa", "tr", "kahve")
		self.assert_nothing_sent_or_written()

	def test_draft_page_foreign_data_denied(self):
		self.site.session.user = "other@example.test"
		self.site.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.call("draft_page", "Bir sayfa", "tr", "kahve")
		self.site.has_permission.assert_called_once_with("Builder Page", "create")
		self.assert_nothing_sent_or_written()

	def test_probe_bob_guest_denied(self):
		self.site.only_for.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.call("probe_bob")
		self.assert_nothing_sent_or_written()

	def test_probe_bob_foreign_data_denied(self):
		self.site.session.user = "other@example.test"
		self.site.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.call("probe_bob")
		self.site.has_permission.assert_called_once_with("PLT AI Settings", "write")
		self.assert_nothing_sent_or_written()

	def test_publish_page_guest_denied(self):
		with self.assertRaises(PermissionError):
			self.call("publish_page", "page-1")
		self.site.get_doc.assert_not_called()
		self.assert_nothing_sent_or_written()

	def test_publish_page_foreign_data_denied(self):
		self.site.session.user = "other@example.test"
		page = self.site.get_doc.return_value
		page.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.call("publish_page", "page-of-another-company")
		page.check_permission.assert_called_once_with("write")
		self.assert_nothing_sent_or_written()

	def test_restore_page_guest_denied(self):
		with self.assertRaises(PermissionError):
			self.call("restore_page", "page-1", "version-1")
		self.site.get_doc.assert_not_called()
		self.assert_nothing_sent_or_written()

	def test_restore_page_foreign_data_denied(self):
		self.site.session.user = "other@example.test"
		page = self.site.get_doc.return_value
		page.check_permission.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.call("restore_page", "page-of-another-company", "version-1")
		page.check_permission.assert_called_once_with("write")
		page.save.assert_not_called()
		self.assert_nothing_sent_or_written()


if __name__ == "__main__":
	unittest.main()
