# SPDX-License-Identifier: MIT
"""SU-01: the suite install check tells code on disk from apps installed on a site.

The check runs inside the tenant bench, where `dev/bin/test` calls it before the test run.
These tests call the same command-line entry point with a fake bench and a fake Frappe.
No Frappe server, Docker or live system is used.
SU-01-A: a trial site with the suite installed passes. The report keeps disk and site apart.
SU-01-B: a check without a site fails, and so does an app that is only on disk.
"""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "dev/site_install_check.py"
SITE = "su-01.localhost"
CORE_SECTIONS = (ROOT / "apps/platform_core/platform_core/modules.txt").read_text().split("\n")


def load_checker():
    spec = importlib.util.spec_from_file_location("site_install_check_under_test", CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSite:
    """A trial site with its own installed apps, sections and users."""

    def __init__(self, installed, sections, users):
        self.installed = list(installed)
        self.sections = dict(sections)
        self.users = dict(users)

    def frappe_module(self):
        frappe = ModuleType("frappe")
        frappe.session = SimpleNamespace(user="Guest")
        frappe.init = Mock()
        frappe.connect = Mock()
        frappe.destroy = Mock()
        frappe.get_installed_apps = Mock(return_value=list(self.installed))
        frappe.get_all = Mock(side_effect=self.get_all)
        frappe.get_roles = Mock(side_effect=lambda user: list(self.users.get(user, {}).get("roles", [])))
        frappe.db = SimpleNamespace(get_value=Mock(side_effect=self.get_user_value))

        def set_user(user):
            frappe.session.user = user

        frappe.set_user = Mock(side_effect=set_user)
        return frappe

    def get_all(self, doctype, filters, pluck):
        if doctype != "Module Def" or pluck != "name":
            raise AssertionError(f"unexpected read of {doctype}")
        return list(self.sections.get(filters["app_name"], []))

    def get_user_value(self, doctype, name, field):
        if doctype != "User" or field != "enabled":
            raise AssertionError(f"unexpected read of {doctype}.{field}")
        user = self.users.get(name)
        return None if user is None else user["enabled"]


class SuiteInstallCheckTests(unittest.TestCase):
    def setUp(self):
        self.checker = load_checker()
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.bench = Path(workspace.name)
        (self.bench / "sites").mkdir()
        self.put_app_on_disk("frappe", ["Core"])
        self.put_app_on_disk("platform_core", CORE_SECTIONS)
        self.put_app_on_disk("tr_localization", ["TR Localization"])

    def put_app_on_disk(self, app, sections):
        package = self.bench / "apps" / app / app
        package.mkdir(parents=True)
        (package / "__init__.py").write_text('__version__ = "16.0.0"\n')
        (package / "modules.txt").write_text("\n".join(sections) + "\n")

    def make_site(self, name=SITE):
        folder = self.bench / "sites" / name
        folder.mkdir()
        (folder / "site_config.json").write_text(json.dumps({"db_name": "_su01"}))

    def run_check(self, site: FakeSite | None, *arguments: str) -> tuple[int, str, Mock | None]:
        """Run the command-line entry point that dev/bin/test calls."""
        frappe = site.frappe_module() if site else ModuleType("frappe")
        output = io.StringIO()
        code = None
        with patch.dict("sys.modules", {"frappe": frappe}), contextlib.redirect_stdout(output):
            with contextlib.redirect_stderr(output):
                try:
                    code = self.checker.main(["--bench", str(self.bench), *arguments])
                except SystemExit as stop:
                    code = stop.code
        return code, output.getvalue(), getattr(frappe, "init", None)

    def full_site(self, **changes) -> FakeSite:
        values = dict(
            installed=["frappe", "platform_core", "tr_localization"],
            sections={
                "frappe": ["Core"],
                "platform_core": CORE_SECTIONS,
                "tr_localization": ["TR Localization"],
            },
            users={
                "Administrator": {"enabled": 1, "roles": ["Administrator", "System Manager"]},
                "desk-user@example.test": {"enabled": 1, "roles": ["Desk User"]},
            },
        )
        values.update(changes)
        return FakeSite(**values)

    def test_su_01_a_installed_suite_passes_and_report_keeps_disk_and_site_apart(self):
        self.assertGreaterEqual(len([name for name in CORE_SECTIONS if name]), 8)
        self.make_site()
        code, output, init = self.run_check(
            self.full_site(), SITE, "--app", "platform_core", "--app", "tr_localization", "--json"
        )
        self.assertEqual(code, 0, output)
        init.assert_called_once_with(SITE, sites_path=str(self.bench / "sites"))
        report = json.loads(output)
        self.assertEqual(report["site"], SITE)
        self.assertEqual(report["on_disk"], ["frappe", "platform_core", "tr_localization"])
        self.assertEqual(report["installed"], ["frappe", "platform_core", "tr_localization"])
        self.assertEqual(report["sections"]["platform_core"]["missing"], [])
        self.assertEqual(report["session"], {"user": "Administrator", "ok": True})
        self.assertEqual(report["problems"], [])

        # Repeatable: a second run on the same site gives the same answer.
        again, second_output, _ = self.run_check(
            self.full_site(), SITE, "--app", "platform_core", "--app", "tr_localization", "--json"
        )
        self.assertEqual((again, json.loads(second_output)), (0, report))

    def test_su_01_b_check_without_a_site_fails(self):
        # No site name at all.
        code, output, _ = self.run_check(None)
        self.assertNotEqual(code, 0)
        # A site name with no site folder: Frappe is never opened.
        code, output, init = self.run_check(self.full_site(), "missing.localhost", "--app", "platform_core")
        self.assertEqual(code, 1, output)
        self.assertIn("missing.localhost", output)
        self.assertIn("no site", output)
        init.assert_not_called()

    def test_app_on_disk_but_not_installed_fails(self):
        self.make_site()
        site = self.full_site(installed=["frappe", "platform_core"])
        code, output, _ = self.run_check(
            site, SITE, "--app", "platform_core", "--app", "tr_localization", "--json"
        )
        self.assertEqual(code, 1)
        report = json.loads(output)
        self.assertIn("tr_localization", report["on_disk"])
        self.assertNotIn("tr_localization", report["installed"])
        self.assertIn("tr_localization is on disk but not installed on su-01.localhost", report["problems"])

    def test_app_missing_from_disk_fails(self):
        self.make_site()
        code, output, _ = self.run_check(self.full_site(), SITE, "--app", "press_tr", "--json")
        self.assertEqual(code, 1)
        self.assertIn("press_tr is not on disk", json.loads(output)["problems"])

    def test_missing_section_fails(self):
        self.make_site()
        sections = {"platform_core": [name for name in CORE_SECTIONS if name and name != "Access"]}
        code, output, _ = self.run_check(
            self.full_site(sections=sections), SITE, "--app", "platform_core", "--json"
        )
        self.assertEqual(code, 1)
        report = json.loads(output)
        self.assertEqual(report["sections"]["platform_core"]["missing"], ["Access"])

    def test_session_user_without_system_manager_role_fails(self):
        self.make_site()
        code, output, _ = self.run_check(
            self.full_site(), SITE, "--app", "platform_core", "--user", "desk-user@example.test", "--json"
        )
        self.assertEqual(code, 1)
        report = json.loads(output)
        self.assertEqual(report["session"], {"user": "desk-user@example.test", "ok": False})
        self.assertIn("desk-user@example.test lacks the System Manager role", report["problems"])

    def test_disabled_or_unknown_session_user_fails(self):
        self.make_site()
        users = {"Administrator": {"enabled": 0, "roles": ["System Manager"]}}
        code, output, _ = self.run_check(
            self.full_site(users=users), SITE, "--app", "platform_core", "--json"
        )
        self.assertEqual(code, 1)
        self.assertIn("Administrator is not an enabled user", json.loads(output)["problems"])
        code, output, _ = self.run_check(
            self.full_site(), SITE, "--app", "platform_core", "--user", "nobody@example.test", "--json"
        )
        self.assertEqual(code, 1)
        self.assertIn("nobody@example.test is not an enabled user", json.loads(output)["problems"])

    def test_frappe_connection_is_closed_after_the_check(self):
        self.make_site()
        site = self.full_site()
        frappe = site.frappe_module()
        with patch.dict("sys.modules", {"frappe": frappe}), contextlib.redirect_stdout(io.StringIO()):
            self.checker.main(["--bench", str(self.bench), SITE, "--app", "platform_core"])
        frappe.destroy.assert_called_once_with()
        self.assertEqual(frappe.session.user, "Administrator")


class TestCommandCallsTheCheckTests(unittest.TestCase):
    """dev/bin/test runs the install check on the test site before the tests."""

    def setUp(self):
        self.script = (ROOT / "dev/bin/test").read_text(encoding="utf-8")

    def test_bin_test_stops_on_a_failed_step(self):
        self.assertIn("set -euo pipefail", self.script.splitlines()[:3])

    def test_install_check_runs_on_the_test_site_before_the_tests(self):
        check = 'env/bin/python /workspace/dev/site_install_check.py "$SITE" --app "$APP"'
        self.assertIn(check, self.script)
        self.assertLess(self.script.index(check), self.script.index('bench --site "$SITE" run-tests'))
        # The tenant image carries dev/ under /workspace/dev, so the container finds the check.
        dockerfile = (ROOT / "dev/Dockerfile.tenant").read_text(encoding="utf-8")
        self.assertIn("COPY --chown=frappe:frappe dev /workspace/dev", dockerfile)


if __name__ == "__main__":
    unittest.main()
