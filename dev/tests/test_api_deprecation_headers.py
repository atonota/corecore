# SPDX-License-Identifier: MIT
"""G-173: a deprecated stable endpoint warns its caller at run time.

The response carries the `Deprecation` header (RFC 9745) and an `X-API-Deprecation` header with
the removal version. The site log gets one warning line. These tests run without Frappe, so a
fake `frappe` module stands in. The real contract check runs here too.
"""

import ast
import importlib
import json
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
HOOKS = APP / "platform_core" / "hooks.py"
sys.path.insert(0, str(ROOT / "dev" / "api_ownership"))

from stability_check import check  # noqa: E402

DEPRECATIONS = {
    "demo.api.begin": {
        "since": "1.1.0",
        "date": "2026-12-22",
        "removal": "2.0.0",
        "replacement": "demo.api.peek",
    }
}
DEPRECATED_AT = int(datetime(2026, 12, 22, tzinfo=timezone.utc).timestamp())


class FakeLogger:
    def __init__(self):
        self.warnings = []

    def warning(self, message):
        self.warnings.append(message)


class FakeHeaders(dict):
    def add(self, name, header_value):
        self[name] = header_value


def fake_frappe(logger):
    module = types.ModuleType("frappe")
    module.local = types.SimpleNamespace(form_dict={})
    module.logger = lambda name=None, **kwargs: logger
    return module


class DeprecationHeaderTest(unittest.TestCase):
    def setUp(self):
        self.logger = FakeLogger()
        self.frappe = fake_frappe(self.logger)
        self.saved = sys.modules.get("frappe")
        sys.modules["frappe"] = self.frappe
        sys.path.insert(0, str(APP))
        self.addCleanup(self.restore)
        for name in list(sys.modules):
            if name.startswith("platform_core"):
                del sys.modules[name]
        self.module = importlib.import_module("platform_core.api_stability.deprecation")

    def restore(self):
        sys.path.remove(str(APP))
        if self.saved is None:
            sys.modules.pop("frappe", None)
        else:
            sys.modules["frappe"] = self.saved
        for name in list(sys.modules):
            if name.startswith("platform_core"):
                del sys.modules[name]

    def call(self, path="/", cmd=None):
        self.frappe.local.form_dict = {"cmd": cmd} if cmd else {}
        response = types.SimpleNamespace(headers=FakeHeaders())
        request = types.SimpleNamespace(path=path)
        self.module.add_deprecation_headers(response, request, deprecations=DEPRECATIONS)
        return response.headers

    def test_deprecated_endpoint_gets_headers_and_a_log_line(self):
        for path in ("/api/method/demo.api.begin", "/api/v2/method/demo.api.begin", "/api/method/demo.api.begin/"):
            with self.subTest(path=path):
                headers = self.call(path)
                self.assertEqual(headers["Deprecation"], f"@{DEPRECATED_AT}")
                self.assertEqual(
                    headers["X-API-Deprecation"],
                    "since=1.1.0; removal=2.0.0; replacement=demo.api.peek",
                )
        self.assertEqual(len(self.logger.warnings), 3)
        self.assertIn("demo.api.begin", self.logger.warnings[0])
        self.assertIn("2.0.0", self.logger.warnings[0])

    def test_form_command_is_recognized(self):
        headers = self.call("/", cmd="demo.api.begin")
        self.assertIn("Deprecation", headers)

    def test_other_endpoints_get_no_headers(self):
        for path in ("/api/method/demo.api.peek", "/api/method/demo.api.begin_more", "/app", "/"):
            with self.subTest(path=path):
                self.assertEqual(self.call(path), {})
        self.assertEqual(self.logger.warnings, [])

    def test_missing_response_is_ignored(self):
        self.module.add_deprecation_headers(None, None, deprecations=DEPRECATIONS)

    def test_replacement_is_optional(self):
        deprecations = {"demo.api.begin": {**DEPRECATIONS["demo.api.begin"], "replacement": ""}}
        self.frappe.local.form_dict = {}
        response = types.SimpleNamespace(headers=FakeHeaders())
        self.module.add_deprecation_headers(
            response, types.SimpleNamespace(path="/api/method/demo.api.begin"), deprecations=deprecations
        )
        self.assertEqual(response.headers["X-API-Deprecation"], "since=1.1.0; removal=2.0.0")

    def test_shipped_file_is_read_by_default(self):
        shipped = json.loads((APP / "platform_core/api_stability/deprecations.json").read_text(encoding="utf-8"))
        self.assertEqual(self.module.load_deprecations(), shipped)


class StabilityContractTest(unittest.TestCase):
    def test_repository_contract_passes(self):
        self.assertEqual(check(ROOT), [])

    def test_hooks_register_the_header(self):
        tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
        after_request = next(
            [element.value for element in node.value.elts if isinstance(element, ast.Constant)]
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "after_request"
        )
        self.assertIn("platform_core.api_stability.deprecation.add_deprecation_headers", after_request)


if __name__ == "__main__":
    unittest.main()
