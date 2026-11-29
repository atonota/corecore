"""G-64: sold apps turn on change tracking through one hook (AJA-3164). Written before the code.

These checks read the source only, so GitHub CI runs them without a Frappe bench.
The running-site checks are in `hrms_tr/tests/test_audited_doctypes.py`.
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HRMS_TR_HOOKS = ROOT / "apps/hrms_tr/hrms_tr/hooks.py"
PLATFORM_HOOKS = ROOT / "apps/platform_core/platform_core/hooks.py"
STEP = ROOT / "apps/platform_core/platform_core/setup/audited_doctypes.py"
HRMS_TR_SETUP = ROOT / "apps/hrms_tr/hrms_tr/setup.py"
ENSURE = "platform_core.setup.audited_doctypes.ensure"
AUDITED = ["Leave Application", "Employee", "Leave Type", "Leave Allocation", "Attendance Request"]


def assignments(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, (ast.List, ast.Dict, ast.Constant, ast.Tuple))
    }


class AuditedDoctypeHookTest(unittest.TestCase):
    def test_hrms_tr_lists_the_five_sold_types(self):
        self.assertEqual(assignments(HRMS_TR_HOOKS)["audited_doctypes"], AUDITED)

    def test_platform_core_runs_the_step_after_migrate_and_install(self):
        hooks = assignments(PLATFORM_HOOKS)
        self.assertIn(ENSURE, hooks["after_migrate"])
        self.assertIn(ENSURE, hooks["after_install"])

    def test_platform_core_does_not_list_its_own_types(self):
        # Platform Core and Press TR keep their settings of today (AJA-3164, item 8).
        self.assertNotIn("audited_doctypes", assignments(PLATFORM_HOOKS))
        self.assertNotIn("audited_doctypes", assignments(ROOT / "apps/press_tr/press_tr/hooks.py"))

    def test_the_step_knows_no_sold_app(self):
        source = STEP.read_text(encoding="utf-8")
        for name in [*AUDITED, "hrms_tr", "HRMS TR", "hrms"]:
            with self.subTest(name=name):
                self.assertNotIn(name, source)

    def test_hrms_tr_removes_its_setters_on_uninstall(self):
        source = HRMS_TR_SETUP.read_text(encoding="utf-8")
        self.assertIn("platform_core.setup.audited_doctypes.remove", source)


if __name__ == "__main__":
    unittest.main()
