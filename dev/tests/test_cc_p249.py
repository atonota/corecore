# SPDX-License-Identifier: MIT
"""CC-P249: `press-ai scaffold-app` writes a complete tenant app skeleton.

A developer starts the command by hand: `python3 -I tools/press-ai/server.py scaffold-app ...`.
These tests call the entry point of that command with the same arguments.

CC-P249-A: the skeleton is generated and installed on a test site. Its own tests pass.
CC-P249-B: the install hook runs a second time on the same site without an error.

No Frappe bench runs in this job. A small fake site stands in for `frappe` (only
`frappe.db.exists` and `frappe.get_doc(...).insert()`). The generated app imports
`frappe` only inside the install hook, so the fake site sees the real hook code.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import io
import json
import sys
import tempfile
import tomllib
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/press-ai"))
sys.path.insert(0, str(ROOT / "apps/platform_core"))

from platform_core import translation_catalog  # noqa: E402
from press_ai.cli import main as press_ai_main  # noqa: E402

APP = "cc_p249"
TITLE = "CC P249"

REQUIRED_FILES = (
    "pyproject.toml",
    "README.md",
    "license.txt",
    "CHANGELOG.md",
    ".gitignore",
    ".pre-commit-config.yaml",
    ".github/workflows/ci.yml",
    f"{APP}/__init__.py",
    f"{APP}/hooks.py",
    f"{APP}/modules.txt",
    f"{APP}/patches.txt",
    f"{APP}/install.py",
    f"{APP}/locale/tr.po",
    f"{APP}/{APP}/__init__.py",
    f"{APP}/tests/__init__.py",
    f"{APP}/tests/test_install.py",
)


class DuplicateEntryError(Exception):
    """Raised by the fake site the way Frappe refuses a second record with the same name."""


class FakeSite:
    """One site database: records by (doctype, name). Inserting an existing name fails."""

    def __init__(self) -> None:
        self.records: dict[tuple[str, str], dict] = {}

    def module(self) -> types.ModuleType:
        site = self
        frappe = types.ModuleType("frappe")
        frappe.DuplicateEntryError = DuplicateEntryError

        class Db:
            @staticmethod
            def exists(doctype, name):
                return name if (doctype, name) in site.records else None

        class Doc:
            def __init__(self, values):
                self.values = dict(values)

            def insert(self, **kwargs):
                if kwargs:
                    raise AssertionError(f"install hook must not pass {sorted(kwargs)}")
                key = (self.values["doctype"], self.values.get("role_name") or self.values["name"])
                if key in site.records:
                    raise DuplicateEntryError(key)
                site.records[key] = self.values
                return self

        frappe.db = Db()
        frappe.get_doc = Doc
        return frappe


def scaffold(dest: Path, *extra: str) -> types.SimpleNamespace:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        returncode = press_ai_main([
            "scaffold-app",
            "--dest", str(dest), "--app-name", APP, "--title", TITLE,
            "--publisher", "Example Publisher", "--email", "dev@example.test",
            "--description", "Test tenant app", "--license", "MIT", *extra,
        ])
    return types.SimpleNamespace(returncode=returncode, stdout=stdout.getvalue(), stderr=stderr.getvalue())


class ScaffoldCommandTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name)
        self.result = scaffold(self.dest)
        self.assertEqual(self.result.returncode, 0, self.result.stderr)
        self.app = self.dest / APP
        self.addCleanup(self._unload)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _unload(self) -> None:
        for name in list(sys.modules):
            if name == APP or name.startswith(APP + ".") or name == "frappe":
                del sys.modules[name]
        if str(self.app) in sys.path:
            sys.path.remove(str(self.app))

    def _hooks(self) -> dict:
        tree = ast.parse((self.app / APP / "hooks.py").read_text(encoding="utf-8"))
        values = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                self.assertNotIn(name, values, f"{name} is assigned twice in hooks.py")
                values[name] = ast.literal_eval(node.value)
        return values

    def _install(self, site: FakeSite) -> None:
        """Run the after_install hook the way `bench install-app` does: resolve the dotted path from hooks.py."""
        sys.modules["frappe"] = site.module()
        if str(self.app) not in sys.path:
            sys.path.insert(0, str(self.app))
        module_name, _, function_name = self._hooks()["after_install"].rpartition(".")
        getattr(importlib.import_module(module_name), function_name)()

    def test_cc_p249_a_skeleton_is_generated_and_installed(self) -> None:
        report = json.loads(self.result.stdout)
        self.assertEqual(report["app"], APP)
        for rel in REQUIRED_FILES:
            self.assertTrue((self.app / rel).is_file(), rel)
        self.assertEqual(sorted(report["files"]), sorted(
            str(p.relative_to(self.app)) for p in self.app.rglob("*") if p.is_file()))

        for path in self.app.rglob("*.py"):
            compile(path.read_text(encoding="utf-8"), str(path), "exec")

        pyproject = tomllib.loads((self.app / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproject["project"]["name"], APP)
        self.assertEqual(pyproject["project"]["requires-python"], ">=3.14")
        self.assertEqual(pyproject["tool"]["bench"]["frappe-dependencies"]["frappe"], ">=16.0.0,<17.0.0")
        self.assertEqual(pyproject["tool"]["ruff"]["target-version"], "py314")
        self.assertIn("select", pyproject["tool"]["ruff"]["lint"])

        hooks = self._hooks()
        self.assertEqual(hooks["app_name"], APP)
        self.assertEqual(hooks["app_title"], TITLE)
        self.assertEqual(hooks["after_install"], f"{APP}.install.after_install")
        self.assertNotIn("scheduler_events", hooks)
        self.assertEqual((self.app / APP / "modules.txt").read_text(encoding="utf-8").split(), TITLE.split())

        rows = translation_catalog.read_rows(self.app / APP / "locale/tr.po")
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row[2], "", row)
            self.assertNotEqual(row[0], row[1], row)
        self.assertIn(f"{TITLE} Manager", {row[0] for row in rows})

        self.assertIn("ruff", (self.app / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
        self.assertIn("unittest discover", (self.app / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        gitignore = (self.app / ".gitignore").read_text(encoding="utf-8").split()
        self.assertIn(".env", gitignore)
        self.assertIn("__pycache__/", gitignore)
        self.assertIn("## [Unreleased]", (self.app / "CHANGELOG.md").read_text(encoding="utf-8"))

        site = FakeSite()
        self._install(site)
        self.assertEqual(list(site.records), [("Role", f"{TITLE} Manager")])

        # The app's own tests run without the fake site, as in the CI job of a new app.
        self._unload()
        report_text = io.StringIO()
        suite = unittest.TestLoader().discover(str(self.app / APP / "tests"), top_level_dir=str(self.app))
        app_tests = unittest.TextTestRunner(stream=report_text).run(suite)
        self.assertTrue(app_tests.wasSuccessful(), report_text.getvalue())
        self.assertGreater(app_tests.testsRun, 0)

    def test_cc_p249_b_second_install_does_not_fail(self) -> None:
        site = FakeSite()
        self._install(site)
        self._install(site)
        self.assertEqual(list(site.records), [("Role", f"{TITLE} Manager")])

        again = scaffold(self.dest)
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("conflict", again.stderr)

    def test_unsafe_input_is_refused(self) -> None:
        for extra in (("--app-name", "frappe"), ("--publisher", 'x"\nimport os')):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as other:
                refused = scaffold(Path(other), *extra)
                self.assertEqual(refused.returncode, 2, refused.stdout)
                self.assertEqual(list(Path(other).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
