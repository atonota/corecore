# SPDX-License-Identifier: MIT
"""CC-01: one app version on two sites, each site with its own database."""

import importlib.util
import json
import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

BOOTSTRAP = Path(__file__).resolve().parents[1] / "bootstrap.py"


def load_bootstrap():
    spec = importlib.util.spec_from_file_location("dev_bootstrap_cc_01", BOOTSTRAP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TwoSitesOneAppTests(unittest.TestCase):
    def setUp(self):
        self.bootstrap = load_bootstrap()
        trial_area = tempfile.TemporaryDirectory()
        self.addCleanup(trial_area.cleanup)
        # An empty trial area: sites A and B get their own folders under sites/.
        self.bench = Path(trial_area.name)
        (self.bench / "sites").mkdir()
        (self.bench / "sites/apps.txt").write_text("frappe\n")
        # A real bench always holds Frappe; the SU-02 check reads its version before the install.
        frappe_package = self.bench / "apps/frappe/frappe"
        frappe_package.mkdir(parents=True)
        (frappe_package / "__init__.py").write_text('__version__ = "16.68.0"\n')
        package = self.bench / "apps/demo_app/demo_app"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text('__version__ = "1.4.2"\n')
        frappe = ModuleType("frappe")
        frappe.init = Mock()
        frappe.connect = Mock()
        frappe.destroy = Mock()
        frappe.db = SimpleNamespace(set_single_value=Mock(), set_default=Mock(), commit=Mock())
        self.new_site = Mock(side_effect=self.create_site_files)
        site_commands = ModuleType("frappe.commands.site")
        site_commands.new_site = SimpleNamespace(main=self.new_site)
        self.modules = {
            "frappe": frappe,
            "frappe.commands": ModuleType("frappe.commands"),
            "frappe.commands.site": site_commands,
            "frappe.translate": SimpleNamespace(set_default_language=Mock()),
        }
        # The real database server is not reached; the new-site stand-in writes the chosen name.
        self.databases = []

    def create_site_files(self, arguments, standalone_mode):
        db_name = arguments[arguments.index("--db-name") + 1]
        self.databases.append(db_name)
        site = Path(arguments[0])
        site.mkdir()
        (site / "site_config.json").write_text(json.dumps({"db_name": db_name}))

    def prepare(self, site, db_name=None):
        environment = {
            "FS_TENANT_SOCKET_PORT": "9000",
            "FS_TENANT_WEB_PORT": "8000",
            "MARIADB_ROOT_PASSWORD": secrets.token_hex(16),
            "ADMIN_PASSWORD": secrets.token_hex(16),
        }
        self.addCleanup(os.chdir, os.getcwd())
        with (
            patch.object(self.bootstrap, "BENCH", self.bench),
            patch.dict(sys.modules, self.modules),
            patch.dict("os.environ", environment),
            patch.object(self.bootstrap.subprocess, "run") as install,
        ):
            report = self.bootstrap.prepare(site, ["demo_app"], db_name=db_name)
        return report, install

    def test_cc_01_a_two_sites_share_the_version_but_not_the_database(self):
        site_a, install_a = self.prepare("test-cc01-a.localhost")
        site_b, install_b = self.prepare("test-cc01-b.localhost")
        self.assertEqual(site_a["apps"], {"demo_app": "1.4.2"})
        self.assertEqual(site_a["apps"], site_b["apps"])
        self.assertNotEqual(site_a["db_name"], site_b["db_name"])
        self.assertEqual(sorted(self.databases), sorted([site_a["db_name"], site_b["db_name"]]))
        for report, install in ((site_a, install_a), (site_b, install_b)):
            site = report["site"]
            install.assert_called_once_with(["bench", "--site", site, "install-app", "demo_app"], check=True)
            config = json.loads((self.bench / "sites" / site / "site_config.json").read_text())
            self.assertEqual(config["db_name"], report["db_name"])

    def test_cc_01_b_same_database_name_stops_the_setup(self):
        self.prepare("test-cc01-a.localhost", db_name="cc01_shared")
        with self.assertRaises(SystemExit) as raised:
            self.prepare("test-cc01-b.localhost", db_name="cc01_shared")
        self.assertIn("cc01_shared", str(raised.exception))
        self.assertIn("test-cc01-a.localhost", str(raised.exception))
        self.assertEqual(self.new_site.call_count, 1)
        self.assertFalse((self.bench / "sites/test-cc01-b.localhost").exists())

    def test_cli_rejects_an_unsafe_database_name(self):
        argv = ["bootstrap.py", "test-a.localhost", "--db-name", "x; drop"]
        with (
            patch.object(sys, "argv", argv),
            patch("sys.stderr"),
            self.assertRaises(SystemExit),
        ):
            self.bootstrap.main()
        self.new_site.assert_not_called()


if __name__ == "__main__":
    unittest.main()
