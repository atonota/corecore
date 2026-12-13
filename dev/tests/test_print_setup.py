# SPDX-License-Identifier: MIT
"""G-51: the registered hooks set the PDF generator, without a site or a database."""

import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
HOOK = "platform_core.config.print_setup.apply"


class PrintSetupTests(unittest.TestCase):
    def setUp(self):
        self.print_settings = {"pdf_generator": "wkhtmltopdf", "pdf_page_size": "A4"}
        self.write = Mock(side_effect=lambda doctype, changes: self.print_settings.update(changes))
        self.frappe = SimpleNamespace(
            db=SimpleNamespace(set_single_value=self.write),
            get_single=Mock(return_value=SimpleNamespace(get=self.print_settings.get)),
        )

    def run_hook(self, event):
        with (
            patch.object(sys, "path", [str(APP), *sys.path]),
            patch.dict(sys.modules, {"frappe": self.frappe}),
        ):
            registered = getattr(importlib.import_module("platform_core.hooks"), event)
            self.assertEqual(registered.count(HOOK), 1, event)
            module_name, function_name = HOOK.rsplit(".", 1)
            getattr(importlib.import_module(module_name), function_name)()

    def test_install_switches_the_site_to_the_headless_browser(self):
        self.run_hook("after_install")
        self.assertEqual(self.print_settings["pdf_generator"], "chrome")
        self.frappe.get_single.assert_called_once_with("Print Settings")

    def test_migrate_repairs_a_site_that_went_back_to_the_old_generator(self):
        self.run_hook("after_migrate")
        self.write.assert_called_once_with("Print Settings", {"pdf_generator": "chrome"})

    def test_second_run_writes_nothing(self):
        self.run_hook("after_migrate")
        self.write.reset_mock()
        self.run_hook("after_migrate")
        self.write.assert_not_called()

    def test_hook_leaves_the_browser_path_and_other_print_settings_alone(self):
        self.run_hook("after_install")
        self.assertEqual(self.print_settings, {"pdf_generator": "chrome", "pdf_page_size": "A4"})
        self.assertNotIn("chromium_path", self.print_settings)


if __name__ == "__main__":
    unittest.main()
