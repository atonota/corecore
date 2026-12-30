# SPDX-License-Identifier: MIT
"""CC-P434: the trial site installs Insights as a separate app at a pinned version."""

import importlib.util
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DECISION = ROOT / "docs/decisions/0052-insights-trial.md"
LOCK = ROOT / "deploy/images/tenant-trial-requirements.lock.txt"


def load_parity():
    sys.path.insert(0, str(ROOT / "deploy/parity"))
    spec = importlib.util.spec_from_file_location("parity_cc_p434", ROOT / "deploy/parity/parity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

GUARD_CHECK = ROOT / "apps/platform_core/platform_core/access/insights_guard_names.py"


def load_guard_check():
    spec = importlib.util.spec_from_file_location("insights_guard_names_cc_p434", GUARD_CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InsightsGuardNamesTest(unittest.TestCase):
    """The trial image build stops when a method a guard overrides is gone from the pinned Insights class."""

    def setUp(self):
        self.check = load_guard_check()
        self.guards = self.check.guarded_methods(ROOT / "apps/platform_core/platform_core")
        self.apps = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.apps)
        (self.apps / "platform_core").symlink_to(ROOT / "apps/platform_core")
        for doctype, methods in self.guards.items():
            self.write_class(doctype, methods)

    WHITELISTED = {
        ("Insights Table v3", "import_to_warehouse"): 'methods=["POST"]',
        ("Insights Table Import Job", "enqueue"): 'methods=["POST"]',
        ("Insights Table Import Job", "bulk_enqueue"): 'methods=["POST"]',
        ("Insights Alert", "send_alert"): 'methods=["POST"]',
        ("Insights Alert", "test_alert"): 'methods=["POST"]',
    }

    def write_class(self, doctype, methods, decorators=None):
        scrubbed = doctype.lower().replace(" ", "_")
        folder = self.apps / "insights/insights/insights/doctype" / scrubbed
        folder.mkdir(parents=True, exist_ok=True)
        overrides = self.WHITELISTED if decorators is None else decorators
        lines = []
        for name in sorted(methods):
            decorator = overrides.get((doctype, name))
            if decorator is not None:
                lines.append(f"    @frappe.whitelist({decorator})\n")
            lines.append(f"    def {name}(self):\n        pass\n")
        body = "".join(lines)
        # A base class in the same file counts, as `InsightsDataSourceDocument` does in v3.52.2.
        (folder / f"{scrubbed}.py").write_text(
            f"class Base:\n{body}\n\nclass {doctype.replace(' ', '')}(Base, Document):\n    pass\n")

    def test_every_guarded_method_is_listed(self):
        for doctype, method in (("Insights Query v3", "get_builder"), ("Insights Chart v3", "get_query"),
            ("Insights Data Source v3", "_get_ibis_backend"), ("Insights Data Source v3", "get_ibis_table"),
            ("Insights Data Source v3", "get_api_client"),
            ("Insights Alert", "send_alert"), ("Insights Alert", "run_message_queries"),
            ("Insights Table v3", "import_to_warehouse"), ("Insights Table Import Job", "bulk_enqueue"),
            ("Insights Team", "validate"), ("Insights Dashboard v3", "validate")):
            with self.subTest(doctype=doctype, method=method):
                self.assertIn(method, self.guards[doctype])
        self.assertEqual(self.check.missing_methods(self.apps), [])

    def test_mismatched_whitelist_or_http_method_stops_the_build(self):
        expected = ["Insights Table v3.import_to_warehouse whitelist"]
        self.write_class("Insights Table v3", self.guards["Insights Table v3"], decorators={})
        self.assertEqual(self.check.missing_methods(self.apps), expected)
        self.write_class(
            "Insights Table v3",
            self.guards["Insights Table v3"],
            decorators={**self.WHITELISTED, ("Insights Table v3", "import_to_warehouse"): 'methods=["GET"]'},
        )
        self.assertEqual(self.check.missing_methods(self.apps), expected)
        self.assertEqual(self.check.main(["check", str(self.apps)]), 1)

    def test_a_renamed_method_stops_the_build(self):
        self.write_class("Insights Query v3", self.guards["Insights Query v3"] - {"get_builder"})
        self.assertEqual(self.check.missing_methods(self.apps), ["Insights Query v3.get_builder"])
        self.assertEqual(self.check.main(["check", str(self.apps)]), 1)

    def test_both_images_run_the_check_after_installing_insights(self):
        command = "env/bin/python -I apps/platform_core/platform_core/access/insights_guard_names.py apps"
        for filename in ("deploy/images/tenant-trial.Dockerfile", "dev/Dockerfile.tenant"):
            with self.subTest(filename=filename):
                text = (ROOT / filename).read_text()
                self.assertIn(f"&& {command} \\\n", text)
                self.assertLess(text.index("-e apps/insights"), text.index(command))
                self.assertLess(text.index(command), text.index("bench build"))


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
        requirements = (
            "ibis-framework==11.0.0", "pandas==2.3.3", "sqlalchemy==2.0.41", "python-telegram-bot==21.4",
        )
        for requirement in requirements:
            self.assertIn(requirement + " \\\n    --hash=sha256:", lock)
        pinned = re.findall(r"(?m)^([a-z0-9-]+)==", lock)
        self.assertEqual(len(pinned), len(set(pinned)))
        comments = [line for line in lock.splitlines() if line.startswith("#")]
        self.assertEqual(len(comments), len(set(comments)))

    def test_license_and_source_are_recorded(self):
        note = DECISION.read_text()
        recorded_facts = (
            "AGPL-3.0", "https://github.com/frappe/insights", self.pins["PARITY_INSIGHTS_COMMIT"],
            ">=15.0.0,<18.0.0", "GuardedInsightsDataSource.get_ibis_table",
        )
        for recorded_fact in recorded_facts:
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
