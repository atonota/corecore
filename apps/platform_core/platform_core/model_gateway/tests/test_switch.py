# SPDX-License-Identifier: MIT
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.model_gateway import adapters, gateway, large_file


class TestSiteSwitch(IntegrationTestCase):
	def test_disabled_gateway_calls_never_reach_adapter(self):
		frappe.db.set_single_value("PLT AI Settings", "disable_ai", 1)
		with patch.object(adapters, "complete") as provider:
			for entry, args in (
				(gateway.complete, ("fixture", [])),
				(gateway.complete_chunk, ("fixture", "chunk", [], 8)),
				(large_file.create_job, ("fixture", "file", "Summarize")),
			):
				with self.subTest(entry=entry.__name__), self.assertRaises(frappe.PermissionError):
					entry(*args)
			provider.assert_not_called()
