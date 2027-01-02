# SPDX-License-Identifier: MIT
"""SU-02: suite version fit is checked before any app is installed.

dev/bootstrap.py calls dev/suite_compat.py before it creates the site and runs install-app.
These tests call bootstrap.prepare and the check's command line with a fake bench and a fake Frappe.
No Frappe server, Docker or live system is used.
SU-02-A: a pinned sample (Frappe 16.68.0, Python 3.14, Suite 66a0209) passes and installs.
SU-02-B: the develop bench seen on the server (Frappe 17.0.0-dev) and a wrong Python stop
before the install and name the versions found.
"""

import contextlib
import importlib.util
import io
import json
import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent
# Frappe 16 declares this Python range; Suite 66a0209 declares its Frappe range (docs/decisions/0053).
FRAPPE_PYTHON = ">=3.14,<3.15"
SUITE_FRAPPE = ">=16.62.0,<18.0.0"


def load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_under_su_02", DEV / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SuiteCompatibilityBeforeInstallTests(unittest.TestCase):
    def setUp(self):
        self.bootstrap = load("bootstrap")
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.bench = Path(workspace.name)
        (self.bench / "sites").mkdir()
        (self.bench / "sites/apps.txt").write_text("frappe\n")
        self.put_app("platform_core", "0.1.0", (ROOT / "apps/platform_core/pyproject.toml").read_text())
        self.put_app("suite", "0.0.1", f'[project]\nrequires-python = ">=3.10"\n'
                     f'[tool.bench.frappe-dependencies]\nfrappe = "{SUITE_FRAPPE}"\n')

    def put_app(self, app, version, pyproject):
        package = self.bench / "apps" / app / app
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text(f'__version__ = "{version}"\n')
        (self.bench / "apps" / app / "pyproject.toml").write_text(pyproject)

    def put_frappe(self, version):
        self.put_app("frappe", version, f'[project]\nrequires-python = "{FRAPPE_PYTHON}"\n')

    def prepare(self, python):
        frappe = ModuleType("frappe")
        frappe.init, frappe.connect, frappe.destroy = Mock(), Mock(), Mock()
        frappe.db = SimpleNamespace(set_single_value=Mock(), set_default=Mock(), commit=Mock())
        new_site = Mock(side_effect=lambda arguments, standalone_mode: (
            Path(arguments[0]).mkdir(), (Path(arguments[0]) / "site_config.json").write_text("{}")))
        site_commands = ModuleType("frappe.commands.site")
        site_commands.new_site = SimpleNamespace(main=new_site)
        modules = {
            "frappe": frappe,
            "frappe.commands": ModuleType("frappe.commands"),
            "frappe.commands.site": site_commands,
            "frappe.translate": SimpleNamespace(set_default_language=Mock()),
        }
        environment = {
            "FS_TENANT_SOCKET_PORT": "9000",
            "FS_TENANT_WEB_PORT": "8000",
            "MARIADB_ROOT_PASSWORD": secrets.token_hex(16),
            "ADMIN_PASSWORD": secrets.token_hex(16),
        }
        self.addCleanup(os.chdir, os.getcwd())
        with (
            patch.object(self.bootstrap, "BENCH", self.bench),
            patch.dict(sys.modules, modules),
            patch.dict("os.environ", environment),
            patch.object(self.bootstrap.platform, "python_version", return_value=python),
            patch.object(self.bootstrap.subprocess, "run") as install,
        ):
            try:
                self.bootstrap.prepare("test-su-02.localhost", ["platform_core", "suite"])
            except SystemExit as stop:
                return str(stop), new_site, install
        return None, new_site, install

    def run_cli(self, python):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = load("suite_compat").main(
                ["--bench", str(self.bench), "--python", python, "--app", "platform_core", "--app", "suite"]
            )
        return code, json.loads(output.getvalue())

    def test_su_02_a_pinned_compatible_sample_passes_and_installs(self):
        self.put_frappe("16.68.0")
        stop, new_site, install = self.prepare("3.14.2")
        self.assertIsNone(stop)
        new_site.assert_called_once()
        self.assertEqual(
            [call.args[0][-1] for call in install.call_args_list], ["platform_core", "suite"]
        )
        code, report = self.run_cli("3.14.2")
        self.assertEqual(code, 0)
        self.assertEqual(report["problems"], [])
        self.assertEqual((report["frappe"], report["target_frappe"], report["python"]), ("16.68.0", 16, "3.14.2"))
        self.assertEqual(report["apps"]["suite"], {"frappe": SUITE_FRAPPE, "python": ">=3.10"})

    def test_su_02_b_develop_bench_and_wrong_python_stop_before_install(self):
        self.put_frappe("17.0.0-dev")
        stop, new_site, install = self.prepare("3.12.3")
        self.assertIsNotNone(stop)
        new_site.assert_not_called()
        install.assert_not_called()
        self.assertFalse((self.bench / "sites/test-su-02.localhost").exists())
        code, report = self.run_cli("3.12.3")
        self.assertEqual(code, 1)
        expected = [
            "frappe 17.0.0-dev is not the target Frappe 16",
            "frappe requires Python >=3.14,<3.15; found 3.12.3",
            "platform_core requires Python >=3.14,<3.15; found 3.12.3",
            "platform_core requires Frappe >=16.56.0,<17.0.0; found 17.0.0-dev",
        ]
        self.assertEqual(report["problems"], expected)
        for problem in expected:
            self.assertIn(problem, stop)
        # Suite's own range admits 17.0.0-dev, so only the target check catches the develop bench.
        self.assertNotIn("suite requires Frappe", stop)

    def test_dev_upper_bound_and_unreadable_range(self):
        compat = load("suite_compat")
        # Raven and Wiki declare <=17.0.0-dev: the develop build fits, the 17.0.0 release does not.
        self.assertTrue(compat.satisfies("17.0.0-dev", ">=15.111.0,<=17.0.0-dev"))
        self.assertFalse(compat.satisfies("17.0.0", ">=15.111.0,<=17.0.0-dev"))
        self.assertTrue(compat.satisfies("16.68.0", "~=16.62"))
        self.assertFalse(compat.satisfies("17.0.0", "~=16.62"))
        self.put_frappe("16.68.0")
        (self.bench / "apps/suite/pyproject.toml").write_text(
            '[tool.bench.frappe-dependencies]\nfrappe = "^16"\n'
        )
        code, report = self.run_cli("3.14.2")
        self.assertEqual(code, 1)
        self.assertEqual(report["problems"], ["suite has an unreadable Frappe range '^16'"])


if __name__ == "__main__":
    unittest.main()
