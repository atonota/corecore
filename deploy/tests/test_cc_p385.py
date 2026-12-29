# SPDX-License-Identifier: MIT
"""CC-P385: the trial site installs Helpdesk and Telephony as separate apps at pinned versions."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DECISION = ROOT / "docs/decisions/0048-helpdesk-telephony-trial.md"
LOCK = ROOT / "deploy/images/tenant-trial-requirements.lock.txt"


def load_parity():
    sys.path.insert(0, str(ROOT / "deploy/parity"))
    spec = importlib.util.spec_from_file_location("parity_cc_p385", ROOT / "deploy/parity/parity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HelpdeskTrialTest(unittest.TestCase):
    def setUp(self):
        self.pins = dict(
            line.split("=", 1)
            for line in (ROOT / "deploy/parity/release.env").read_text().splitlines()
            if line and not line.startswith("#")
        )

    def test_release_image_does_not_carry_the_trial_apps(self):
        """The owner allowed the two apps in the trial environment only."""
        for filename in ("tenant.Dockerfile", "tenant-requirements.lock.txt"):
            text = (ROOT / "deploy/images" / filename).read_text().lower()
            for name in ("helpdesk", "telephony", "twilio", "textblob"):
                with self.subTest(filename=filename, name=name):
                    self.assertNotIn(name, text)
        self.assertNotIn("tenant-trial", (ROOT / "deploy/bin/build-release").read_text())

    def test_both_images_pin_the_release_versions(self):
        self.assertEqual(self.pins["PARITY_HELPDESK_TAG"], "v16.4.0")
        for key in ("PARITY_HELPDESK_COMMIT", "PARITY_TELEPHONY_COMMIT"):
            self.assertRegex(self.pins[key], r"^[0-9a-f]{40}$")
        for filename in ("deploy/images/tenant-trial.Dockerfile", "dev/Dockerfile.tenant"):
            with self.subTest(filename=filename):
                text = (ROOT / filename).read_text()
                for name in ("HELPDESK_TAG", "HELPDESK_COMMIT", "TELEPHONY_COMMIT"):
                    self.assertIn(f"ARG {name}={self.pins['PARITY_' + name]}\n", text)
                # The clone is checked against the pinned commit; a moved tag stops the build.
                self.assertIn('test "$(git -C apps/helpdesk rev-parse HEAD)" = "$HELPDESK_COMMIT"', text)
                self.assertIn('test "$(git -C apps/telephony rev-parse HEAD)" = "$TELEPHONY_COMMIT"', text)
                self.assertIn("https://github.com/frappe/helpdesk.git", text)
                self.assertIn("https://github.com/frappe/telephony.git", text)
                self.assertNotIn("whatsapp", text.lower())
                # The Helpdesk page imports socketio_port from common_site_config.json at build time.
                self.assertRegex(
                    text, r"bench set-config -gp socketio_port 9000 \\\n    && bench build --apps \S*telephony,helpdesk"
                )

    def test_trial_site_installs_telephony_before_helpdesk(self):
        parity = load_parity()
        apps = parity.installable_apps()
        self.assertLess(apps.index("platform_core"), apps.index("telephony"))
        self.assertLess(apps.index("telephony"), apps.index("helpdesk"))
        self.assertNotIn("whatsapp", apps)

    def test_python_dependencies_are_hashed(self):
        lock = LOCK.read_text()
        for requirement in ("textblob==0.18.0.post0", "twilio==8.5.0", "bleach==6.4.0"):
            self.assertIn(requirement + " \\\n    --hash=sha256:", lock)
        pinned = re.findall(r"(?m)^([a-z0-9-]+)==", lock)
        self.assertEqual(len(pinned), len(set(pinned)))

    def test_license_and_source_are_recorded(self):
        note = DECISION.read_text()
        for recorded_fact in (
            "AGPL-3.0",
            "https://github.com/frappe/helpdesk",
            "https://github.com/frappe/telephony",
            self.pins["PARITY_HELPDESK_COMMIT"],
            self.pins["PARITY_TELEPHONY_COMMIT"],
        ):
            self.assertIn(recorded_fact, note)

    def test_core_app_does_not_copy_helpdesk(self):
        core = ROOT / "apps/platform_core/platform_core"
        self.assertFalse((core / "helpdesk").exists())
        hooks = (core / "hooks.py").read_text()
        self.assertNotRegex(hooks, r"(?m)^required_apps\s*=")


if __name__ == "__main__":
    unittest.main()
