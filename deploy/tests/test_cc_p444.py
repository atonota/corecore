# SPDX-License-Identifier: MIT
"""CC-P444 (1/4): only the trial image installs Frappe Wiki as a separate app at a pinned version."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TENANT = ROOT / "deploy/images/tenant.Dockerfile"
TRIAL = ROOT / "deploy/images/tenant-trial.Dockerfile"
LOCK = ROOT / "deploy/images/tenant-trial-requirements.lock.txt"
DECISION = ROOT / "docs/decisions/0050-frappe-wiki.md"
WIKI_PACKAGES = ("markdown-it-py==4.3.0", "mdit-py-plugins==0.7.0", "mdurl==0.1.2", "nh3==0.3.8")
WIKI_TAG = "v3.7.0"
WIKI_COMMIT = "4ddc7dc06fcc4585eb293f5d3a5932abe43ab35c"


def load_parity():
    sys.path.insert(0, str(ROOT / "deploy/parity"))
    spec = importlib.util.spec_from_file_location("parity_cc_p444", ROOT / "deploy/parity/parity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def apps_txt(text):
    """The apps that the image appends to sites/apps.txt, in order."""
    groups = re.findall(r"printf '((?:\\n\w+)+)\\n' >> sites/apps.txt", text)
    return [app for group in groups for app in group.split("\\n") if app]


class WikiPinTest(unittest.TestCase):
    def test_release_image_does_not_carry_wiki(self):
        # deploy/bin/build-release builds the live image from tenant.Dockerfile only.
        self.assertNotIn("tenant-trial", (ROOT / "deploy/bin/build-release").read_text())
        for filename in ("tenant.Dockerfile", "tenant-requirements.lock.txt"):
            text = (ROOT / "deploy/images" / filename).read_text().lower()
            for name in ("wiki", *(package.split("==")[0] for package in WIKI_PACKAGES)):
                with self.subTest(filename=filename, name=name):
                    self.assertNotIn(name, text)

    def test_decision_note_records_the_trial_only_limit(self):
        note = DECISION.read_text()
        for recorded_fact in ("MIT", WIKI_COMMIT, "yalnız deneme", "tenant-trial.Dockerfile",
                              "wiki/wiki/doctype/wiki_page/wiki_page.json", "XSS"):
            self.assertIn(recorded_fact, note)

    def test_release_record_pins_the_wiki_tag_and_commit(self):
        pins = load_parity().pins()
        self.assertEqual(pins["PARITY_WIKI_TAG"], WIKI_TAG)
        self.assertEqual(pins["PARITY_WIKI_COMMIT"], WIKI_COMMIT)

    def test_images_clone_wiki_at_the_pinned_commit(self):
        for path in (TRIAL, ROOT / "dev/Dockerfile.tenant"):
            with self.subTest(image=path.name):
                text = path.read_text()
                self.assertIn(f"ARG WIKI_TAG={WIKI_TAG}\n", text)
                self.assertIn(f"ARG WIKI_COMMIT={WIKI_COMMIT}\n", text)
                self.assertIn('--branch "$WIKI_TAG" https://github.com/frappe/wiki.git apps/wiki', text)
                # A moved tag stops the build.
                self.assertIn('test "$(git -C apps/wiki rev-parse HEAD)" = "$WIKI_COMMIT"', text)
                self.assertIn("-e apps/wiki", text)
                self.assertRegex(text, r"bench build --apps \S*\bwiki\b")

    def test_wiki_stays_a_separate_app(self):
        # The source is cloned into apps/wiki; our apps do not copy or require it.
        self.assertNotIn("COPY", "\n".join(
            line for line in TRIAL.read_text().splitlines() if "wiki" in line.lower()))
        for app in ("platform_core", "tr_localization"):
            hooks = (ROOT / "apps" / app / app / "hooks.py").read_text()
            self.assertNotRegex(hooks, r"required_apps\s*=.*wiki", app)

    def test_python_dependencies_are_hashed(self):
        lock = LOCK.read_text()
        for requirement in WIKI_PACKAGES:
            self.assertIn(requirement + " \\\n    --hash=sha256:", lock)
        pinned = re.findall(r"(?m)^([a-z0-9-]+)==", lock)
        self.assertEqual(len(pinned), len(set(pinned)))


class WikiAppOrderTest(unittest.TestCase):
    def test_trial_image_adds_wiki_after_the_core(self):
        self.assertEqual(apps_txt(TENANT.read_text()), ["tr_localization", "platform_core"])
        self.assertEqual(
            apps_txt(TRIAL.read_text()), ["wiki", "suite", "telephony", "helpdesk", "raven", "insights"]
        )

    def test_development_image_has_the_same_order(self):
        apps = apps_txt((ROOT / "dev/Dockerfile.tenant").read_text())
        self.assertEqual(apps[:3], ["tr_localization", "platform_core", "wiki"])

    def test_trial_site_installs_wiki_before_the_trial_apps(self):
        apps = load_parity().installable_apps()
        self.assertEqual(apps[:5], ["frappe", "erpnext", "tr_localization", "platform_core", "wiki"])


if __name__ == "__main__":
    unittest.main()
