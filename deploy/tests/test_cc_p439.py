# SPDX-License-Identifier: MIT
"""CC-P439: the trial site installs Raven as a separate app at a pinned version."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DECISION = ROOT / "docs/decisions/0049-raven-trial.md"
LOCK = ROOT / "deploy/images/tenant-trial-requirements.lock.txt"


def load_parity():
    sys.path.insert(0, str(ROOT / "deploy/parity"))
    spec = importlib.util.spec_from_file_location("parity_cc_p439", ROOT / "deploy/parity/parity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RavenTrialTest(unittest.TestCase):
    def setUp(self):
        self.pins = dict(
            line.split("=", 1)
            for line in (ROOT / "deploy/parity/release.env").read_text().splitlines()
            if line and not line.startswith("#")
        )

    def test_release_image_does_not_carry_raven(self):
        for filename in ("tenant.Dockerfile", "tenant-requirements.lock.txt"):
            text = (ROOT / "deploy/images" / filename).read_text().lower()
            for name in ("raven", "openai", "markitdown", "blurhash"):
                with self.subTest(filename=filename, name=name):
                    self.assertNotIn(name, text)

    def test_both_images_pin_the_release_version(self):
        self.assertEqual(self.pins["PARITY_RAVEN_TAG"], "v3.3.0")
        self.assertRegex(self.pins["PARITY_RAVEN_COMMIT"], r"^[0-9a-f]{40}$")
        for filename in ("deploy/images/tenant-trial.Dockerfile", "dev/Dockerfile.tenant"):
            with self.subTest(filename=filename):
                text = (ROOT / filename).read_text()
                for name in ("RAVEN_TAG", "RAVEN_COMMIT"):
                    self.assertIn(f"ARG {name}={self.pins['PARITY_' + name]}\n", text)
                # A moved tag stops the build.
                self.assertIn('test "$(git -C apps/raven rev-parse HEAD)" = "$RAVEN_COMMIT"', text)
                self.assertIn("https://github.com/frappe/raven.git", text)
                self.assertRegex(text, r"bench build --apps \S*helpdesk,raven\n")

    def test_trial_site_installs_raven_after_the_core(self):
        apps = load_parity().installable_apps()
        self.assertLess(apps.index("platform_core"), apps.index("raven"))

    def test_python_dependencies_are_hashed(self):
        lock = LOCK.read_text()
        for requirement in ("openai==3.76.1", "markitdown==0.1.10", "pandas==2.3.3", "blurhash-python==1.2.2"):
            self.assertIn(requirement + " \\\n    --hash=sha256:", lock)
        pinned = re.findall(r"(?m)^([a-z0-9-]+)==", lock)
        self.assertEqual(len(pinned), len(set(pinned)))

    def test_license_and_source_are_recorded(self):
        note = DECISION.read_text()
        for recorded_fact in ("AGPL-3.0", "https://github.com/frappe/raven", self.pins["PARITY_RAVEN_COMMIT"],
                              ">=15.111.0,<=17.0.0-dev"):
            self.assertIn(recorded_fact, note)

    def test_core_app_does_not_copy_or_require_raven(self):
        core = ROOT / "apps/platform_core/platform_core"
        self.assertFalse((core / "raven").exists())
        self.assertNotRegex((core / "hooks.py").read_text(), r"(?m)^required_apps\s*=")
        adapter = (core / "access/raven_access.py").read_text()
        self.assertNotRegex(adapter, r"(?m)^\s*(from|import) raven\b")


if __name__ == "__main__":
    unittest.main()
