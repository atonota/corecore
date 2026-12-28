# SPDX-License-Identifier: MIT
"""CC-P405: the first stable endpoints are declared and a breaking change stops the check.

Each test copies the real contract files and the real app code into a temporary folder.
The command line entry point of the check then runs on that copy with the same argument that
CI and a developer pass: the backend folder.

Run: python3 -I -m unittest discover -s dev/api_ownership -p 'test_cc_p405.py'
"""

import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dev/api_ownership"))

import stability_check  # noqa: E402

COPIED_FILES = (
    "contracts/api-ownership.json",
    "contracts/api-stability.json",
    "docs/api-changelog.md",
    "apps/platform_core/platform_core/api_stability/deprecations.json",
)
STABLE = (
    "platform_core.api.app_modules.call",
    "platform_core.api.meta.get_schema",
    "platform_core.api.shell.get_bootstrap",
)
APP_MODULES = "apps/platform_core/platform_core/api/app_modules.py"


def copy_python_only(directory, names):
    """Keep folders and Python files. Skip everything else, such as front-end builds."""
    return [
        name
        for name in names
        if name in ("node_modules", "__pycache__")
        or (not (Path(directory) / name).is_dir() and not name.endswith(".py"))
    ]


class FirstStableEndpointsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.copy = Path(directory.name)
        shutil.copytree(ROOT / "apps", self.copy / "apps", ignore=copy_python_only)
        for relative_path in COPIED_FILES:
            target = self.copy / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative_path, target)

    def run_check(self):
        """Run `stability_check.py <copy>` through its main function and capture its output."""
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["stability_check.py", str(self.copy)]),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            returncode = stability_check.main()
        return SimpleNamespace(returncode=returncode, stdout=stdout.getvalue(), stderr=stderr.getvalue())

    def replace_in_copy(self, relative_path, old, new):
        path = self.copy / relative_path
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_check_passes_today_and_reports_the_stable_count(self):
        outcome = self.run_check()
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertIn(f"Stable endpoints: {len(STABLE)}.", outcome.stdout)
        for endpoint in STABLE:
            self.assertIn(endpoint, outcome.stdout)

    def test_changed_required_parameter_of_a_stable_endpoint_fails_with_its_name(self):
        self.replace_in_copy(
            APP_MODULES,
            "def call(module: str, action: str, params",
            "def call(module: str, operation: str, params",
        )
        outcome = self.run_check()
        self.assertEqual(outcome.returncode, 1, outcome.stdout)
        self.assertIn("platform_core.api.app_modules.call: the code signature differs", outcome.stderr)

    def test_changed_parameter_of_an_experimental_endpoint_passes(self):
        self.replace_in_copy(
            APP_MODULES,
            "def call_action(module: str, action: str):",
            "def call_action(module: str, operation: str):",
        )
        outcome = self.run_check()
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertIn(f"Stable endpoints: {len(STABLE)}.", outcome.stdout)


if __name__ == "__main__":
    unittest.main()
