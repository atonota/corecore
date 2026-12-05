"""G-123: no Content-Security-Policy that the backend sends allows `unsafe-eval`.

The panel evaluates conditions without eval or new Function, so its policy must not need
`unsafe-eval`. A fake `frappe` and `werkzeug` stand in, so the test needs no Frappe bench.
The bench tests in shell/test_panel_page.py check the same policies on real responses.
"""

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
UNSAFE = ("unsafe-eval", "wasm-unsafe-eval", "unsafe-inline")


def directives(policy: str) -> dict[str, list[str]]:
	parsed = {}
	for part in policy.split(";"):
		tokens = part.split()
		if tokens:
			parsed[tokens[0]] = tokens[1:]
	return parsed


class FakeResponse:
	def __init__(self):
		self.headers = {}
		# A success status: the guest error rule in headers.py leaves the body alone.
		self.status_code = 200


class TestNoUnsafeEval(unittest.TestCase):
	def load_headers(self):
		frappe = types.ModuleType("frappe")
		frappe.local = types.SimpleNamespace(response_headers={}, path=None)
		# headers.py imports the guest error rule, which imports the translation function.
		frappe._ = lambda text, context=None: text
		werkzeug = types.ModuleType("werkzeug")
		wrappers = types.ModuleType("werkzeug.wrappers")
		wrappers.Request = wrappers.Response = object
		modules = {"frappe": frappe, "werkzeug": werkzeug, "werkzeug.wrappers": wrappers}
		with mock.patch.dict(sys.modules, modules), mock.patch.object(sys, "path", [str(APP), *sys.path]):
			sys.modules.pop("platform_core.shell.headers", None)
			module = importlib.import_module("platform_core.shell.headers")
			sys.modules.pop("platform_core.shell.headers", None)
		return module, frappe

	def test_panel_and_login_policies_restrict_scripts_without_eval(self):
		headers, _unused = self.load_headers()
		for name, policy in (
			("login", headers.STRICT_CSP),
			("panel", headers.panel_csp("test-nonce")),
		):
			with self.subTest(policy=name):
				parsed = directives(policy)
				self.assertEqual(parsed["script-src"], ["'self'"])
				self.assertEqual(parsed["default-src"], ["'self'"])
				for token in UNSAFE:
					self.assertNotIn(f"'{token}'", policy)

	def test_sent_headers_do_not_allow_eval(self):
		headers, frappe = self.load_headers()
		for path in ("login", "app"):
			with self.subTest(path=path):
				frappe.local.path = path
				frappe.local.response_headers = {}
				response = FakeResponse()
				headers.add_security_headers(response)
				self.assertNotIn("unsafe-eval", response.headers["Content-Security-Policy"])

	def test_no_python_string_in_the_apps_allows_eval(self):
		# A policy string anywhere in the apps would be a way around the two checks above.
		offenders = []
		for path in sorted((ROOT / "apps").rglob("*.py")):
			tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
			for node in ast.walk(tree):
				if isinstance(node, ast.Constant) and isinstance(node.value, str) and "unsafe-eval" in node.value:
					if path.name.startswith("test_"):
						continue
					offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
		self.assertEqual(offenders, [])


if __name__ == "__main__":
	unittest.main()
