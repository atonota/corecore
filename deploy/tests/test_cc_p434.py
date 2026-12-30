# SPDX-License-Identifier: MIT
"""CC-P434: the trial site installs Insights as a separate app at a pinned version."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DECISION = ROOT / "docs/decisions/0051-insights-trial.md"
LOCK = ROOT / "deploy/images/tenant-trial-requirements.lock.txt"


def load_parity():
    sys.path.insert(0, str(ROOT / "deploy/parity"))
    spec = importlib.util.spec_from_file_location("parity_cc_p434", ROOT / "deploy/parity/parity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InsightsTrialTest(unittest.TestCase):
    def setUp(self):
        self.pins = dict(
            line.split("=", 1)
            for line in (ROOT / "deploy/parity/release.env").read_text().splitlines()
            if line and not line.startswith("#")
        )

    def test_release_image_does_not_carry_insights(self):
        for filename in ("tenant.Dockerfile", "tenant-requirements.lock.txt"):
            text = (ROOT / "deploy/images" / filename).read_text().lower()
            for name in ("insights", "ibis-framework", "clickhouse"):
                with self.subTest(filename=filename, name=name):
                    self.assertNotIn(name, text)

    def test_both_images_pin_the_release_version(self):
        self.assertEqual(self.pins["PARITY_INSIGHTS_TAG"], "v3.52.2")
        self.assertRegex(self.pins["PARITY_INSIGHTS_COMMIT"], r"^[0-9a-f]{40}$")
        for filename in ("deploy/images/tenant-trial.Dockerfile", "dev/Dockerfile.tenant"):
            with self.subTest(filename=filename):
                text = (ROOT / filename).read_text()
                for name in ("INSIGHTS_TAG", "INSIGHTS_COMMIT"):
                    self.assertIn(f"ARG {name}={self.pins['PARITY_' + name]}\n", text)
                # A moved tag stops the build.
                self.assertIn('test "$(git -C apps/insights rev-parse HEAD)" = "$INSIGHTS_COMMIT"', text)
                self.assertIn("https://github.com/frappe/insights.git", text)
                self.assertIn("-e apps/insights", text)
                self.assertRegex(text, r"bench build --apps \S*insights\S*\n")
        # The adapter closes Insights unless the installed version is the pinned one.
        adapter = (ROOT / "apps/platform_core/platform_core/access/insights_access.py").read_text()
        self.assertIn(f'INSIGHTS_VERSION = "{self.pins["PARITY_INSIGHTS_TAG"][1:]}"\n', adapter)

    def test_trial_site_installs_insights_after_the_core(self):
        apps = load_parity().installable_apps()
        self.assertLess(apps.index("platform_core"), apps.index("insights"))

    def test_python_dependencies_are_hashed(self):
        lock = LOCK.read_text()
        for requirement in ("ibis-framework==11.0.0", "pandas==2.3.3", "sqlalchemy==2.0.41", "python-telegram-bot==21.4"):
            self.assertIn(requirement + " \\\n    --hash=sha256:", lock)
        pinned = re.findall(r"(?m)^([a-z0-9-]+)==", lock)
        self.assertEqual(len(pinned), len(set(pinned)))
        comments = [line for line in lock.splitlines() if line.startswith("#")]
        self.assertEqual(len(comments), len(set(comments)))

    def test_license_and_source_are_recorded(self):
        note = DECISION.read_text()
        for recorded_fact in ("AGPL-3.0", "https://github.com/frappe/insights", self.pins["PARITY_INSIGHTS_COMMIT"],
                              ">=15.0.0,<18.0.0"):
            self.assertIn(recorded_fact, note)

    def test_core_app_does_not_copy_or_require_insights(self):
        core = ROOT / "apps/platform_core/platform_core"
        self.assertFalse((core / "insights").exists())
        self.assertNotRegex((core / "hooks.py").read_text(), r"(?m)^required_apps\s*=")
        adapter = (core / "access/insights_access.py").read_text()
        self.assertNotRegex(adapter, r"(?m)^\s*(from|import) insights\b")

    def test_live_site_run_is_marked_not_run_until_executed(self):
        tests = ROOT / "apps/platform_core/platform_core/tests"
        unit_text = (tests / "test_cc_p434.py").read_text()
        site_text = (tests / "test_cc_p434_site.py").read_text()
        note_text = DECISION.read_text()
        self.assertNotIn("proven in `test_cc_p434_site.py`", unit_text)
        for text in (unit_text, site_text, note_text):
            self.assertIn("not_run", text)


if __name__ == "__main__":
    unittest.main()
