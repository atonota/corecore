"""A new tenant site starts in en-GB with a filled IANA time zone (AJA-1778)."""

import importlib.util
import json
import os
import secrets
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

BOOTSTRAP = Path(__file__).resolve().parents[1] / "bootstrap.py"


def load_bootstrap():
    spec = importlib.util.spec_from_file_location("dev_bootstrap_under_test", BOOTSTRAP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NewTenantSiteLocaleTests(unittest.TestCase):
    def setUp(self):
        self.bootstrap = load_bootstrap()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bench = Path(self.temp.name)
        (self.bench / "sites").mkdir()
        self.system_settings = {}
        self.defaults = {}
        self.set_language = Mock(side_effect=lambda lang: self.defaults.update(lang=lang))
        self.frappe = ModuleType("frappe")
        self.frappe.init = Mock()
        self.frappe.connect = Mock()
        self.frappe.destroy = Mock()
        self.frappe.db = SimpleNamespace(
            set_single_value=Mock(side_effect=lambda doctype, values: self.system_settings.update(values)),
            set_default=Mock(side_effect=lambda key, default_value: self.defaults.update({key: default_value})),
            commit=Mock(),
        )
        self.new_site = Mock(side_effect=self.create_site_files)
        site_commands = ModuleType("frappe.commands.site")
        site_commands.new_site = SimpleNamespace(main=self.new_site)
        self.modules = {
            "frappe": self.frappe,
            "frappe.commands": ModuleType("frappe.commands"),
            "frappe.commands.site": site_commands,
            "frappe.translate": SimpleNamespace(set_default_language=self.set_language),
        }

    def create_site_files(self, arguments, standalone_mode):
        site = Path(arguments[0])
        site.mkdir()
        (site / "site_config.json").write_text("{}")

    def run_in_sites(self, site="test-locale.localhost", time_zone=None):
        # Each run gets a random throwaway value, so no secret is written in the test.
        environment = {
            "FS_TENANT_SOCKET_PORT": "9000",
            "FS_TENANT_WEB_PORT": "8000",
            "MARIADB_ROOT_PASSWORD": secrets.token_hex(16),
            "ADMIN_PASSWORD": secrets.token_hex(16),
        }
        (self.bench / "sites/apps.txt").write_text("frappe\n")
        arguments = [] if time_zone is None else [time_zone]
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        with (
            patch.object(self.bootstrap, "BENCH", self.bench),
            patch.dict(sys.modules, self.modules),
            patch.dict("os.environ", environment),
            patch.object(self.bootstrap.subprocess, "run"),
        ):
            self.bootstrap.prepare(site, [], *arguments)

    def test_new_site_language_is_en_gb(self):
        self.run_in_sites()
        self.new_site.assert_called_once()
        self.assertEqual(self.system_settings["language"], "en-GB")
        self.set_language.assert_called_once_with("en-GB")
        self.assertEqual(self.defaults["lang"], "en-GB")

    def test_new_site_time_zone_is_filled_when_none_is_given(self):
        self.run_in_sites()
        time_zone = self.system_settings.get("time_zone")
        self.assertTrue(time_zone)
        self.assertEqual(time_zone, self.bootstrap.DEFAULT_TIME_ZONE)
        self.assertEqual(self.defaults["time_zone"], time_zone)
        self.frappe.db.commit.assert_called_once_with()

    def test_given_iana_time_zone_is_written(self):
        self.run_in_sites(time_zone="Europe/Berlin")
        self.assertEqual(self.system_settings["time_zone"], "Europe/Berlin")

    def test_invalid_time_zone_stops_before_the_site_is_created(self):
        for bad_time_zone in ("Mars/Olympus", "", "GMT+3", "../etc/passwd"):
            with self.subTest(time_zone=bad_time_zone):
                with self.assertRaises(SystemExit) as raised:
                    self.run_in_sites(time_zone=bad_time_zone)
                self.assertIn("time zone", str(raised.exception))
                self.assertIn("IANA", str(raised.exception))
                self.new_site.assert_not_called()
                self.assertEqual(self.system_settings, {})

    def test_cli_rejects_invalid_time_zone(self):
        stderr = StringIO()
        argv = ["bootstrap.py", "test-a.localhost", "--time-zone", "Nowhere/City"]
        with patch.object(sys, "argv", argv), redirect_stderr(stderr), self.assertRaises(SystemExit):
            self.bootstrap.main()
        self.assertIn("IANA", stderr.getvalue())
        self.new_site.assert_not_called()

    def test_existing_site_is_not_created_again(self):
        self.run_in_sites()
        self.new_site.reset_mock()
        self.system_settings.clear()
        self.run_in_sites()
        self.new_site.assert_not_called()
        self.assertEqual(self.system_settings, {})
        config = self.bench / "sites/test-locale.localhost/site_config.json"
        self.assertTrue(json.loads(config.read_text())["allow_tests"])

    def test_only_test_sites_lift_the_user_creation_throttle(self):
        # The full platform_core run creates more than 60 users in one minute (AJA-7149).
        self.run_in_sites()
        config = self.bench / "sites/test-locale.localhost/site_config.json"
        limit = json.loads(config.read_text())["throttle_user_limit"]
        self.assertEqual(limit, self.bootstrap.TEST_USER_LIMIT)
        self.run_in_sites(site="dev.localhost")
        config = self.bench / "sites/dev.localhost/site_config.json"
        self.assertNotIn("throttle_user_limit", json.loads(config.read_text()))

    def test_interrupted_setup_resumes_at_the_locale_step(self):
        self.frappe.connect.side_effect = [ConnectionError("database went away"), None]
        with self.assertRaises(ConnectionError):
            self.run_in_sites()
        self.assertEqual(self.system_settings, {})
        self.run_in_sites()
        self.new_site.assert_called_once()
        self.assertEqual(self.system_settings["language"], "en-GB")
        self.assertEqual(self.defaults["lang"], "en-GB")
        self.assertEqual(self.system_settings["time_zone"], self.bootstrap.DEFAULT_TIME_ZONE)
        self.assertEqual(self.defaults["time_zone"], self.bootstrap.DEFAULT_TIME_ZONE)

    def test_resumed_setup_keeps_the_given_time_zone(self):
        self.frappe.connect.side_effect = [ConnectionError("database went away"), None]
        with self.assertRaises(ConnectionError):
            self.run_in_sites(time_zone="Europe/Berlin")
        self.run_in_sites(time_zone="Europe/Berlin")
        self.assertEqual(self.system_settings["time_zone"], "Europe/Berlin")

    def test_resumed_setup_without_a_time_zone_keeps_the_first_choice(self):
        # dev/bin/start resumes without --time-zone, so the marker must hold the first choice.
        self.frappe.connect.side_effect = [ConnectionError("database went away"), None]
        with self.assertRaises(ConnectionError):
            self.run_in_sites(time_zone="Europe/Berlin")
        self.run_in_sites()
        self.assertEqual(self.system_settings["time_zone"], "Europe/Berlin")
        self.assertEqual(self.defaults["time_zone"], "Europe/Berlin")

    def test_setup_stopped_before_site_files_keeps_the_first_choice(self):
        # The new-site command can stop before site_config.json exists.
        self.new_site.side_effect = [ConnectionError("database went away"), self.create_site_files]
        with self.assertRaises(ConnectionError):
            self.run_in_sites(time_zone="Europe/Berlin")
        self.new_site.side_effect = self.create_site_files
        self.run_in_sites()
        self.assertEqual(self.new_site.call_count, 2)
        self.assertEqual(self.system_settings["time_zone"], "Europe/Berlin")
        self.assertEqual(self.defaults["time_zone"], "Europe/Berlin")

    def test_finished_site_is_not_changed_after_a_resumed_setup(self):
        self.frappe.connect.side_effect = [ConnectionError("database went away"), None, None]
        with self.assertRaises(ConnectionError):
            self.run_in_sites()
        self.run_in_sites()
        self.system_settings.clear()
        self.run_in_sites(time_zone="Europe/Berlin")
        self.assertEqual(self.system_settings, {})
        self.assertEqual(self.frappe.connect.call_count, 2)


if __name__ == "__main__":
    unittest.main()
