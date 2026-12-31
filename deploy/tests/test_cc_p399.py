# SPDX-License-Identifier: MIT
"""CC-P399: only the trial image installs Frappe Suite as a separate app at a pinned commit."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DECISION = ROOT / "docs/decisions/0053-suite-trial.md"
LOCK = ROOT / "deploy/images/tenant-trial-requirements.lock.txt"
ADAPTER = ROOT / "apps/platform_core/platform_core/ai/writer_assistant_api.py"
SUITE_COMMIT = "66a0209221d1eaee26042cdaadda8d26ff3a6f1a"
SUITE_PACKAGES = (
    "anthropic==2.25.0",
    "av==19.1.0",
    "boto3==1.43.127",
    "icalendar==6.1.3",
    "jmaplib==3.0.1",
    "lmdb==1.7.5",
    "mimemapper==0.4.1",
    "msgpack==1.2.4",
    "pycrdt==0.14.8",
    "pydenticon==0.3.1",
    "pymupdf==v1.27.2.2",
    "tantivy==0.26.2",
    "webauthn==2.8.0",
    "wrapt==1.17.3",
)
SUITE_ONLY_NAMES = ("suite", "pycrdt", "mimemapper", "jmaplib", "tantivy", "lmdb", "pydenticon", "webauthn")


def load_parity():
    sys.path.insert(0, str(ROOT / "deploy/parity"))
    spec = importlib.util.spec_from_file_location("parity_cc_p399", ROOT / "deploy/parity/parity.py")
    parity_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parity_module)
    return parity_module


class SuiteTrialTest(unittest.TestCase):
    def setUp(self):
        self.pins = dict(
            line.split("=", 1)
            for line in (ROOT / "deploy/parity/release.env").read_text().splitlines()
            if line and not line.startswith("#")
        )

    def test_release_image_does_not_carry_suite(self):
        self.assertNotIn("tenant-trial", (ROOT / "deploy/bin/build-release").read_text())
        self.assertFalse((ROOT / "deploy/images/suite-trial.Dockerfile").exists())
        for filename in ("tenant.Dockerfile", "tenant-requirements.lock.txt"):
            dockerfile_text = (ROOT / "deploy/images" / filename).read_text().lower()
            for package_name in SUITE_ONLY_NAMES:
                with self.subTest(filename=filename, name=package_name):
                    self.assertNotIn(package_name, dockerfile_text)

    def test_trial_and_dev_images_pin_the_suite_commit(self):
        self.assertEqual(self.pins.get("PARITY_SUITE_COMMIT"), SUITE_COMMIT)
        for filename in ("deploy/images/tenant-trial.Dockerfile", "dev/Dockerfile.tenant"):
            with self.subTest(filename=filename):
                dockerfile_text = (ROOT / filename).read_text()
                self.assertIn(f"ARG SUITE_COMMIT={SUITE_COMMIT}\n", dockerfile_text)
                self.assertIn("https://github.com/frappe/suite.git", dockerfile_text)
                self.assertIn('test "$(git -C apps/suite rev-parse HEAD)" = "$SUITE_COMMIT"', dockerfile_text)
                self.assertIn("(cd apps/suite && pnpm install --frozen-lockfile)", dockerfile_text)
                self.assertIn("-e apps/suite", dockerfile_text)
                self.assertRegex(dockerfile_text, r"printf '(?:\\n\w+)*\\nsuite(?:\\n\w+)*\\n' >> sites/apps.txt")
                self.assertRegex(dockerfile_text, r"bench build --apps \S*\bsuite\b")
        adapter_text = ADAPTER.read_text()
        self.assertIn("deploy/images/tenant-trial.Dockerfile", adapter_text)
        self.assertIn(SUITE_COMMIT, adapter_text)
        self.assertNotIn("suite-trial.Dockerfile", adapter_text)

    def test_trial_site_installs_suite_after_the_core(self):
        apps = load_parity().installable_apps()
        self.assertIn("suite", apps)
        self.assertLess(apps.index("platform_core"), apps.index("suite"))
        trial_lines = (ROOT / "deploy/images/tenant-trial.Dockerfile").read_text().splitlines()
        self.assertNotIn("COPY", "\n".join(line for line in trial_lines if "suite" in line.lower()))
        core = ROOT / "apps/platform_core/platform_core"
        self.assertFalse((core / "suite").exists())
        self.assertNotRegex((core / "hooks.py").read_text(), r"(?m)^required_apps\s*=")

    def test_python_dependencies_and_decision_note_are_recorded(self):
        lock_text = LOCK.read_text()
        for requirement in SUITE_PACKAGES:
            self.assertIn(requirement + " \\\n    --hash=sha256:", lock_text)
        pinned = re.findall(r"(?m)^([a-z0-9-]+)==", lock_text)
        self.assertEqual(len(pinned), len(set(pinned)))
        decision_note = DECISION.read_text()
        for recorded_fact in (
            "AGPL-3.0",
            "https://github.com/frappe/suite",
            SUITE_COMMIT,
            "tenant-trial.Dockerfile",
            "yalnız deneme",
        ):
            self.assertIn(recorded_fact, decision_note)


if __name__ == "__main__":
    unittest.main()
