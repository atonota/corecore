# SPDX-License-Identifier: MIT
"""Exercise the support queue setup through the install and migration entry point."""

import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2] / "apps/platform_core"
QUEUE = "Automation Trigger Queue"


class TestSupportQueueSetup(unittest.TestCase):
    def run_setup(self, *, queue_exists, app_name=None):
        frappe = ModuleType("frappe")
        frappe._ = str
        frappe.db = Mock()
        frappe.db.exists.side_effect = lambda dt, name: dt == "DocType" and name == QUEUE and queue_exists
        custom = ModuleType("frappe.custom.doctype.custom_field.custom_field")
        custom.create_custom_field = Mock()
        with (
            patch.object(sys, "path", [str(APP), *sys.path]),
            patch.dict(sys.modules, {"frappe": frappe, custom.__name__: custom}),
        ):
            from platform_core.identity import support_automation
            from platform_core.setup import support

            with patch.object(support_automation, "frappe", frappe):
                support.ensure_fields(app_name)
        return custom.create_custom_field.call_args_list

    def test_install_adds_both_marks_even_without_helpdesk(self):
        calls = self.run_setup(queue_exists=True)
        self.assertEqual(len(calls), 2)
        fields = {}
        for call in calls:
            doctype, field = call.args
            self.assertEqual(doctype, QUEUE)
            fields[field["fieldname"]] = field
        self.assertEqual(set(fields), {"custom_plt_support_session", "custom_plt_support_link"})
        for name, field in fields.items():
            with self.subTest(name=name):
                self.assertEqual(field["fieldtype"], "Data")
                self.assertEqual(field["length"], 140)
                for flag in ("read_only", "no_copy", "print_hide", "set_only_once"):
                    self.assertEqual(field[flag], 1)
                self.assertEqual(field["translatable"], 0)
                self.assertTrue(field["description"].strip())

    def test_missing_queue_and_other_app_installs_leave_the_queue_alone(self):
        self.assertEqual(self.run_setup(queue_exists=False), [])
        for app_name in ("helpdesk", "other_app"):
            with self.subTest(app_name=app_name):
                self.assertEqual(self.run_setup(queue_exists=True, app_name=app_name), [])
