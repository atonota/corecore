"""G-54 version and branch policy and the Release Group dependency pins.

DevOps copies deploy/environments/release-group-v16.json into Press (Release Group, Bench
Dependency Version, Frappe Version and Site). These tests read that file. The expected values
come from the G-54 text of issue #331, not from the file.

Left to the live server (no code): the first Deploy Candidate resolves python3.14 from
deadsnakes and prints node 24.x, the six-month auto-update hold and the weekly manual window.
"""

import importlib.util
import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PINS_FILE = REPO / "deploy" / "environments" / "release-group-v16.json"
APP_RELEASE_FILE = REPO / "apps" / "press_tr" / "press_tr" / "app_release.py"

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


def load_app_release():
    spec = importlib.util.spec_from_file_location("g54_app_release", APP_RELEASE_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
        engines = self.pins["frappe_engines"]
        self.assertEqual(engines["node"], f">={FRAPPE_NODE_ENGINE_MAJOR}")
        node_major = int(self.dependencies["NODE_VERSION"].split(".")[0])
        self.assertGreaterEqual(node_major, FRAPPE_NODE_ENGINE_MAJOR)

    def test_wkhtmltopdf_overrides_press_fixture_default(self):
        fixture = self.pins["press_fixture_defaults"]["WKHTMLTOPDF_VERSION"]
        self.assertEqual(fixture, PRESS_FIXTURE_WKHTMLTOPDF)
        self.assertNotEqual(self.dependencies["WKHTMLTOPDF_VERSION"], fixture)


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
    """The file records the policy. Applying it on the server is a live step."""

    @classmethod
    def setUpClass(cls):
        cls.policy = json.loads(PINS_FILE.read_text(encoding="utf-8"))["site_policy"]

    def test_skip_auto_updates_on(self):
        self.assertEqual(self.policy["skip_auto_updates"], 1)

    def test_first_six_months(self):
        self.assertEqual(self.policy["initial_months"], 6)

    def test_weekly_manual_deploy_window(self):
        self.assertEqual(self.policy["manual_deploy_window"], "weekly")


if __name__ == "__main__":
    unittest.main()
