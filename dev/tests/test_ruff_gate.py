# SPDX-License-Identifier: MIT
"""dev/bin/ruff checks the three directories with the pinned ruff version (AJA-6069)."""

import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "dev/bin/ruff"
APPS = ("apps/platform_core", "apps/press_tr", "dev")
LOCK = ROOT / "dev/requirements-ruff.txt"

FAKE_RUFF = """#!/usr/bin/env bash
if [ "$1" = --version ]; then echo "ruff ${FAKE_RUFF_VERSION}"; exit 0; fi
printf '%s\\n' "$*" >> "$FAKE_RUFF_LOG"
if [ -n "${FAKE_RUFF_FAIL:-}" ] && [ "$*" = "$FAKE_RUFF_FAIL" ]; then exit 1; fi
exit 0
"""


def pinned_version():
    match = re.search(r'^RUFF_VERSION="?([0-9.]+)"?$', SCRIPT.read_text(encoding="utf-8"), re.M)
    if match is None:
        raise AssertionError("dev/bin/ruff must declare RUFF_VERSION")
    return match.group(1)


class RuffGateTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        base = Path(self.scratch.name)
        self.ruff = base / "ruff"
        self.ruff.write_text(FAKE_RUFF, encoding="utf-8")
        self.ruff.chmod(self.ruff.stat().st_mode | stat.S_IXUSR)
        self.log = base / "calls.log"

    def run_script(self, version, **extra):
        env = {key: setting for key, setting in os.environ.items() if not key.startswith("GIT_")}
        env.update(RUFF=str(self.ruff), FAKE_RUFF_LOG=str(self.log), FAKE_RUFF_VERSION=version, **extra)
        return subprocess.run([str(SCRIPT)], cwd=ROOT, env=env, capture_output=True, text=True, check=False)

    def calls(self):
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def test_checks_lint_and_format_of_the_three_directories(self):
        run = self.run_script(pinned_version())
        self.assertEqual(run.returncode, 0, run.stderr)
        for app in APPS:
            with self.subTest(app=app):
                self.assertIn(f"check {app}", self.calls())
                self.assertIn(f"format --check {app}", self.calls())

    def test_a_failing_app_fails_the_gate_but_every_app_is_still_checked(self):
        run = self.run_script(pinned_version(), FAKE_RUFF_FAIL="check apps/platform_core")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("format --check apps/press_tr", self.calls())

    def test_another_ruff_version_is_rejected_before_any_check(self):
        run = self.run_script("0.0.1")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(pinned_version(), run.stderr)
        self.assertEqual(self.calls(), [])

    def test_missing_ruff_names_the_install_command(self):
        env = {key: setting for key, setting in os.environ.items() if not key.startswith("GIT_")}
        env["RUFF"] = str(Path(self.scratch.name) / "missing-ruff")
        run = subprocess.run([str(SCRIPT)], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("dev/requirements-ruff.txt", run.stderr)

    def test_the_lock_and_the_tenant_image_pin_the_same_version(self):
        version = pinned_version()
        self.assertRegex(LOCK.read_text(encoding="utf-8"), rf"(?m)^ruff=={re.escape(version)} ")
        dockerfile = (ROOT / "dev/Dockerfile.tenant").read_text(encoding="utf-8")
        self.assertIn(f"ruff=={version}", dockerfile)


if __name__ == "__main__":
    unittest.main()
