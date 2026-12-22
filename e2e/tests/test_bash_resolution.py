"""Check how the live preview selects its Bash executable."""

import json
import os
import runpy
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SUITE = Path(__file__).resolve().parents[1]
COMMAND = SUITE / "bin" / "merge-preview"
PLAYWRIGHT_VERSION = "1.64.0"
# The panel tests of platform_core also use the axe package (test_platform_playwright.py).
PACKAGES = {"@axe-core/playwright": "4.13.0", "@playwright/test": PLAYWRIGHT_VERSION}


def load_preview(bash_path):
    find_executable = shutil.which
    with patch("shutil.which", side_effect=lambda name: bash_path if name == "bash" else find_executable(name)) as find:
        preview = runpy.run_path(str(COMMAND))
    return preview, find


class BashResolutionTest(unittest.TestCase):
    def test_resolves_bash_once_and_launches_with_its_absolute_path(self):
        preview, find = load_preview("/tools/bash")
        with tempfile.TemporaryDirectory(dir=os.environ.get("PANE_SCRATCH_DIR")) as directory:
            root = Path(directory)
            suite = root / "checkout" / "e2e"
            suite.mkdir(parents=True)
            (suite / "fake-provider.mjs").touch()
            dependency_bin = suite / "node_modules" / ".bin"
            dependency_bin.mkdir(parents=True)
            (dependency_bin / "playwright").touch()
            preview["run_live"].__globals__["SUITE"] = suite
            worktree = root / "worktree"
            with patch("subprocess.Popen") as popen:
                preview["run_live"](worktree, {}, root.resolve())
            self.assertEqual(popen.call_args.args[0][0], "/tools/bash")
            # The suite files sit in e2e at the root of the worktree, where runtime.sh reads them.
            self.assertTrue((worktree / "e2e" / "fake-provider.mjs").is_file())
            self.assertEqual((worktree / "node_modules").resolve(), (suite / "node_modules").resolve())
        self.assertEqual(sum(call.args == ("bash",) for call in find.call_args_list), 1)

    def test_names_the_install_command_when_the_packages_are_missing(self):
        preview, _ = load_preview("/tools/bash")
        with tempfile.TemporaryDirectory(dir=os.environ.get("PANE_SCRATCH_DIR")) as directory:
            root = Path(directory)
            suite = root / "checkout" / "e2e"
            suite.mkdir(parents=True)
            (suite / "fake-provider.mjs").touch()
            # Packages outside the suite folder do not count: neither the root of the checkout
            # nor the folder above it.
            for outside in (root / "checkout", root):
                outside_bin = outside / "node_modules" / ".bin"
                outside_bin.mkdir(parents=True)
                (outside_bin / "playwright").touch()
            preview["run_live"].__globals__["SUITE"] = suite
            worktree = root / "worktree"
            with patch("subprocess.Popen") as popen:
                with self.assertRaises(preview["MergeError"]) as raised:
                    preview["run_live"](worktree, {}, root.resolve())
                popen.assert_not_called()
            self.assertIn("npm ci --prefix e2e", str(raised.exception))
            self.assertFalse((worktree / "node_modules").exists())

    def test_refuses_missing_or_relative_bash_before_preparing_the_worktree(self):
        for bash_path in (None, "tools/bash"):
            with self.subTest(bash_path=bash_path), tempfile.TemporaryDirectory(
                dir=os.environ.get("PANE_SCRATCH_DIR"),
            ) as directory:
                preview, _ = load_preview(bash_path)
                worktree = Path(directory)
                with patch("subprocess.Popen") as popen:
                    with self.assertRaisesRegex(preview["MergeError"], "absolute.*Bash"):
                        preview["run_live"](worktree, {}, worktree.resolve())
                    popen.assert_not_called()
                self.assertEqual(list(worktree.iterdir()), [])


class PackageManifestTest(unittest.TestCase):
    def test_the_manifest_pins_playwright_to_an_exact_version_with_a_lock_file(self):
        manifest = json.loads((SUITE / "package.json").read_text(encoding="utf-8"))
        self.assertIs(manifest.get("private"), True)
        packages = {**manifest.get("dependencies", {}), **manifest.get("devDependencies", {})}
        # An exact version has no range sign such as ^ or ~ in front of it.
        self.assertEqual(packages, PACKAGES)
        lock = json.loads((SUITE / "package-lock.json").read_text(encoding="utf-8"))
        root = lock["packages"][""]
        locked = {**root.get("dependencies", {}), **root.get("devDependencies", {})}
        self.assertEqual(locked, PACKAGES)
        for name in ("@playwright/test", "playwright", "playwright-core"):
            self.assertEqual(lock["packages"][f"node_modules/{name}"]["version"], PLAYWRIGHT_VERSION)
