# SPDX-License-Identifier: MIT
"""Tests of dev/bin/press-tr-unit-tests, the press_tr gate of the GitHub CI (AJA-3492)."""

import importlib.util
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "dev/bin/press-tr-unit-tests"


def load_runner():
    loader = SourceFileLoader("press_tr_unit_tests", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
FAILING = (
    "import unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.fail('bad')\n"
)
NEEDS_BENCH = "import frappe_that_does_not_exist  # noqa: F401\n"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.runner = load_runner()
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.app = Path(workspace.name) / "press_tr"
        self.tests = self.app / "tests"
        self.tests.mkdir(parents=True)
        # A helper module beside the tests, like rate_stubs.py in the real folder.
        (self.tests / "helper_stubs.py").write_text("VALUE = 1\n", encoding="utf-8")

    def write(self, name, text):
        (self.tests / name).write_text(text, encoding="utf-8")

    def run_runner(self, bench_only=None, expected_failures=None):
        return self.runner.run(self.tests, self.app, bench_only or {}, expected_failures or {})

    def test_passing_tests_give_zero(self):
        self.write("test_a.py", PASSING)
        self.write("test_b.py", "from helper_stubs import VALUE\n" + PASSING)
        self.assertEqual(self.run_runner(), 0)

    def test_a_failing_test_fails_the_gate(self):
        self.write("test_a.py", PASSING)
        self.write("test_b.py", FAILING)
        self.assertNotEqual(self.run_runner(), 0)

    def test_a_new_test_that_needs_the_bench_fails_until_it_is_listed(self):
        # A new file runs by default. It cannot hide by being left out of a list.
        self.write("test_a.py", PASSING)
        self.write("test_bench.py", NEEDS_BENCH)
        self.assertNotEqual(self.run_runner(), 0)
        self.assertEqual(self.run_runner(bench_only={"test_bench": "needs frappe"}), 0)

    def test_a_stale_bench_entry_fails_the_gate(self):
        self.write("test_a.py", PASSING)
        self.assertNotEqual(self.run_runner(bench_only={"test_gone": "needs frappe"}), 0)

    def test_an_expected_failure_must_still_fail(self):
        self.write("test_a.py", PASSING)
        self.write("test_known.py", FAILING)
        self.assertEqual(self.run_runner(expected_failures={"test_known": "PR #1"}), 0)
        self.write("test_known.py", PASSING)
        self.assertNotEqual(self.run_runner(expected_failures={"test_known": "PR #1"}), 0)

    def test_the_app_folder_is_importable(self):
        package = self.app / "press_tr"
        package.mkdir()
        (package / "__init__.py").write_text("NAME = 'press_tr'\n", encoding="utf-8")
        self.write("test_a.py", "from press_tr import NAME\n" + PASSING)
        self.assertEqual(self.run_runner(), 0)

    def test_no_test_file_is_an_error(self):
        self.assertNotEqual(self.run_runner(), 0)


class RealListTests(unittest.TestCase):
    def test_every_listed_file_exists_and_has_a_reason(self):
        runner = load_runner()
        tests = ROOT / "apps/press_tr/tests"
        for name, reason in {**runner.BENCH_ONLY, **runner.EXPECTED_FAILURES}.items():
            with self.subTest(name=name):
                self.assertTrue((tests / f"{name}.py").is_file())
                self.assertTrue(reason.strip())
        self.assertFalse(set(runner.BENCH_ONLY) & set(runner.EXPECTED_FAILURES))


if __name__ == "__main__":
    unittest.main()
