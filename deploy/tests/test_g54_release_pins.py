"""G-54 version and branch policy and the Release Group dependency pins.

DevOps copies deploy/environments/release-group-v16.json into Press (Release Group, Bench
Dependency Version, Frappe Version and Site). These tests read that file. The expected values
come from the G-54 text of issue #331, not from the file.

The site policy tests run deploy/site_policy.py, the code that turns the policy into Site
settings. Left to the live server: the first Deploy Candidate resolves python3.14 and prints
node 24.x.
"""

import importlib.util
import json
import unittest
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PINS_FILE = REPO / "deploy" / "environments" / "release-group-v16.json"
APP_RELEASE_FILE = REPO / "apps" / "press_tr" / "press_tr" / "app_release.py"
SITE_POLICY_FILE = REPO / "deploy" / "site_policy.py"

# G-54: "frappe, erpnext, hrms, payments, webshop 'version-16', frappe/crm 'main'".
VERSION_16_APPS = ("frappe", "erpnext", "hrms", "payments", "webshop")
CRM_APP = "frappe/crm"
# G-54: "Bench Dependency Version 'Version 16' ...".
BENCH_DEPENDENCIES = {
    "PYTHON_VERSION": "3.14",
    "NODE_VERSION": "24.12.0",
    "WKHTMLTOPDF_VERSION": "0.12.6",
    "BENCH_VERSION": "5.31.0",
    "PIP": "25.3",
    "NVM": "0.39.x",
}
# G-54: "frappe v16 engines node >=24" and "fixture default 0.12.5 override".
FRAPPE_NODE_ENGINE_MAJOR = 24
PRESS_FIXTURE_WKHTMLTOPDF = "0.12.5"
# G-54: "environment_variables TZ=Europe/Istanbul, LANG=tr_TR.UTF-8".
ENVIRONMENT_VARIABLES = {"TZ": "Europe/Istanbul", "LANG": "tr_TR.UTF-8"}
# G-54: "skip_auto_updates=1 for the first 6 months, weekly manual release window".
SITE_HOLD_MONTHS = 6
MANUAL_DEPLOY_WINDOW = "weekly"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_app_release():
    return load_module("g54_app_release", APP_RELEASE_FILE)


class AppBranchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.branches = json.loads(PINS_FILE.read_text(encoding="utf-8"))["release_group"]["app_branches"]

    def test_version_16_apps(self):
        for app in VERSION_16_APPS:
            with self.subTest(app=app):
                self.assertEqual(self.branches[app], "version-16")

    def test_crm_uses_main_because_it_has_no_version_16_branch(self):
        self.assertEqual(self.branches[CRM_APP], "main")

    def test_no_other_app_is_pinned(self):
        self.assertEqual(set(self.branches), {*VERSION_16_APPS, CRM_APP})

    def test_g14_app_sources_use_the_same_branch(self):
        # G-14 App Sources and G-54 pins must not drift apart.
        app_release = load_app_release()
        for app, source in app_release.APP_SOURCES.items():
            with self.subTest(app=app):
                self.assertEqual(source.branch, self.branches[app])


class BenchDependencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pins = json.loads(PINS_FILE.read_text(encoding="utf-8"))
        cls.dependencies = cls.pins["release_group"]["bench_dependency_version"]

    def test_dependency_version_name(self):
        self.assertEqual(self.dependencies["name"], "Version 16")

    def test_each_dependency_pin(self):
        for key, expected in BENCH_DEPENDENCIES.items():
            with self.subTest(key=key):
                self.assertEqual(self.dependencies[key], expected)

    def test_node_meets_frappe_v16_engine(self):
        node_major = int(self.dependencies["NODE_VERSION"].split(".")[0])
        self.assertGreaterEqual(node_major, FRAPPE_NODE_ENGINE_MAJOR)

    def test_wkhtmltopdf_overrides_press_fixture_default(self):
        self.assertNotEqual(self.dependencies["WKHTMLTOPDF_VERSION"], PRESS_FIXTURE_WKHTMLTOPDF)


class ReleaseGroupSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pins = json.loads(PINS_FILE.read_text(encoding="utf-8"))
        cls.group = cls.pins["release_group"]

    def test_frappe_version_16_is_default(self):
        self.assertEqual(self.group["frappe_version"], {"name": "Version 16", "default": 1})

    def test_environment_variables(self):
        self.assertEqual(self.group["environment_variables"], ENVIRONMENT_VARIABLES)

    def test_app_cache_on(self):
        self.assertEqual(self.group["use_app_cache"], 1)

    def test_delta_builds_on(self):
        self.assertEqual(self.group["use_delta_builds"], 1)


class SitePolicyTest(unittest.TestCase):
    """Runs the code that turns the site policy of the pins file into Site settings."""

    @classmethod
    def setUpClass(cls):
        cls.site_policy = load_module("g54_site_policy", SITE_POLICY_FILE)
        cls.created = date(2026, 1, 31)

    def settings_on(self, today):
        return self.site_policy.site_update_settings(self.created, today)

    def test_new_site_skips_auto_updates(self):
        self.assertEqual(self.settings_on(self.created)["skip_auto_updates"], 1)

    def test_hold_ends_after_six_months(self):
        hold_until = self.site_policy.add_months(self.created, SITE_HOLD_MONTHS)
        self.assertEqual(hold_until, date(2026, 7, 31))
        self.assertEqual(self.settings_on(self.created)["hold_until"], hold_until)
        self.assertEqual(self.settings_on(date(2026, 7, 30))["skip_auto_updates"], 1)
        self.assertEqual(self.settings_on(hold_until)["skip_auto_updates"], 0)

    def test_short_month_clamps_hold_end(self):
        hold_until = self.site_policy.add_months(date(2026, 8, 31), SITE_HOLD_MONTHS)
        self.assertEqual(hold_until, date(2027, 2, 28))

    def test_weekly_manual_deploy_window_during_hold(self):
        self.assertEqual(self.settings_on(date(2026, 3, 1))["manual_deploy_window"], MANUAL_DEPLOY_WINDOW)
        self.assertIsNone(self.settings_on(date(2026, 8, 1))["manual_deploy_window"])


if __name__ == "__main__":
    unittest.main()
