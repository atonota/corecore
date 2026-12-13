# SPDX-License-Identifier: MIT
"""G-145: the /panel response sends the Trusted Types directive in report-only mode.

The report-only header activates violation reporting in supporting browsers without breaking
existing DOM sinks. Enforcing policies stay untouched until violation counts stay at zero.
"""

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
PANEL_PAGE = APP / "platform_core" / "www" / "panel.py"


class TestPanelTrustedTypes(unittest.TestCase):
	def load_headers(self):
		frappe = types.ModuleType("frappe")
		frappe.local = types.SimpleNamespace(response_headers={}, path=None)
		frappe._ = lambda text, context=None: text
		werkzeug = types.ModuleType("werkzeug")
		wrappers = types.ModuleType("werkzeug.wrappers")
		wrappers.Request = wrappers.Response = object
		modules = {"frappe": frappe, "werkzeug": werkzeug, "werkzeug.wrappers": wrappers}
		with mock.patch.dict(sys.modules, modules), mock.patch.object(sys, "path", [str(APP), *sys.path]):
			sys.modules.pop("platform_core.shell.headers", None)
			module = importlib.import_module("platform_core.shell.headers")
			sys.modules.pop("platform_core.shell.headers", None)
		return module

	def test_panel_headers_adds_trusted_types_in_report_mode(self):
		headers_module = self.load_headers()
		sent = headers_module.panel_headers("test-nonce")
		self.assertEqual(len(sent), 2)
		self.assertEqual(
			sent,
			{
				"Content-Security-Policy": headers_module.panel_csp("test-nonce"),
				"Content-Security-Policy-Report-Only": "require-trusted-types-for 'script'",
			},
		)

	def test_enforcing_policies_do_not_require_trusted_types(self):
		headers_module = self.load_headers()
		policies = (
			("panel", headers_module.panel_csp("test-nonce")),
			("strict", headers_module.STRICT_CSP),
			("base", headers_module.BASE_CSP),
		)
		for policy_name, policy_text in policies:
			with self.subTest(policy=policy_name):
				self.assertNotIn("require-trusted-types-for", policy_text)

	def test_panel_page_applies_panel_headers(self):
		source = PANEL_PAGE.read_text(encoding="utf-8")
		self.assertIn("panel_headers(", source)
		self.assertNotIn('response_headers["Content-Security-Policy"] = panel_csp', source)


if __name__ == "__main__":
	unittest.main()
