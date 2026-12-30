# SPDX-License-Identifier: MIT
"""The model gateway HTTP suite stays split by responsibility (SIZE-CC-02).

`platform_core.model_gateway.tests.http_fixture.run` loads `TestModelHTTP` from
`platform_core/api/test_model.py`. The class gathers its cases from mixins.
These checks read the source, so they run without a Frappe site.
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "apps" / "platform_core" / "platform_core"
SUITE = PACKAGE / "api" / "test_model.py"
FIXTURE = PACKAGE / "model_gateway" / "tests" / "http_fixture.py"
MAX_LINES = 999
# The suite had these checks before the split. A split must not lose or add one.
# CC-P372 added the two guard checks and the bearer key success check of the Responses endpoint.
EXPECTED_TEST_COUNT = 90
ENDPOINT_GUARDS = ("_guest_denied", "_foreign_data_denied")


def parse(path):
    return ast.parse(path.read_text(encoding="utf-8"))


def find_class(tree, name):
    return next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == name)


def member_names(node):
    return [member.name for member in node.body if isinstance(member, ast.FunctionDef)]


def suite_parts():
    """Return (path, class node) for `TestModelHTTP` and each mixin it inherits from this package."""
    tree = parse(SUITE)
    suite = find_class(tree, "TestModelHTTP")
    sources = {
        alias.asname or alias.name: node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("platform_core.")
        for alias in node.names
    }
    parts = [(SUITE, suite)]
    for base in suite.bases:
        if isinstance(base, ast.Name) and base.id in sources:
            path = PACKAGE.parent.joinpath(*sources[base.id].split(".")).with_suffix(".py")
            parts.append((path, find_class(parse(path), base.id)))
    return parts


class ModelHTTPLayoutTests(unittest.TestCase):
    def test_suite_and_its_parts_stay_within_the_line_limit(self):
        for path, _ in suite_parts():
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                lines = len(path.read_text(encoding="utf-8").splitlines())
                self.assertLessEqual(lines, MAX_LINES)

    def test_fixture_runner_still_loads_every_check_once(self):
        source = FIXTURE.read_text(encoding="utf-8")
        self.assertIn("from platform_core.api.test_model import TestModelHTTP", source)
        self.assertIn("loadTestsFromTestCase(TestModelHTTP)", source)
        parts = suite_parts()
        self.assertIn("TestCase", ast.unparse(parts[0][1].bases[-1]))
        seen = {}
        for path, node in parts:
            for name in member_names(node):
                self.assertNotIn(name, seen, f"{name} is defined in {seen.get(name)} and {path.name}")
                seen[name] = path.name
        tests = [name for name in seen if name.startswith("test_")]
        self.assertEqual(len(tests), EXPECTED_TEST_COUNT)

    def test_endpoint_guard_checks_stay_in_the_file_the_security_gate_reads(self):
        path, suite = suite_parts()[0]
        own = set(member_names(suite))
        for other_path, node in suite_parts()[1:]:
            for name in member_names(node):
                with self.subTest(name=name):
                    self.assertFalse(name.endswith(ENDPOINT_GUARDS), f"{name} moved to {other_path.name}")
        self.assertTrue(any(name.endswith(ENDPOINT_GUARDS) for name in own), path.name)


if __name__ == "__main__":
    unittest.main()
