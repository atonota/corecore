# SPDX-License-Identifier: MIT
"""The CC-P346 suite stays split by responsibility (SIZE-CC-23).

`test_cc_p346.py` keeps the test class. The trial site and the sync clients live in
helper modules without the `test_` prefix, so discovery still finds the same four tests.
These checks read the source, so they run without a Frappe site.
"""

import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "apps" / "platform_core" / "platform_core" / "tests"
SUITE = TESTS / "test_cc_p346.py"
PARTS = (TESTS / "cc_p346_trial_site.py", TESTS / "cc_p346_sync_clients.py")
BASELINE = ROOT / "dev" / "ai_readiness" / "file_length_baseline.json"
MAX_LINES = 999
# The suite had these tests before the split. A split must not lose or rename one.
EXPECTED_TESTS = [
    "test_cc_p346_a_leaving_idpass_organization_closes_frappe_record_and_revokes_corporate_roles",
    "test_cc_p346_a_failed_role_revocation_rolls_back_membership_closure_in_same_transaction",
    "test_cc_p346_b_manual_modification_by_administrator_is_rejected",
    "test_cc_p346_c_diverged_sources_report_differences_and_approved_remediation_proposal",
]
# Module names other code may import from `test_cc_p346` before the split.
EXPORTED_NAMES = (
    "CCP346TrialSite",
    "DirectSyncTenantClient",
    "FakeIdpassKeycloak",
    "NoOpPressClient",
    "TrialFrappeDocument",
    "REAL_FRAPPE",
    "ORG_ID",
    "TRIAL_SITE",
)


def top_level_names(tree):
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
    return names


class CCP346LayoutTests(unittest.TestCase):
    def test_suite_and_its_parts_stay_within_the_line_limit(self):
        for path in (SUITE, *PARTS):
            with self.subTest(path=path.name):
                self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), MAX_LINES)
        files = json.loads(BASELINE.read_text(encoding="utf-8"))["files"]
        self.assertNotIn(SUITE.relative_to(ROOT).as_posix(), files)

    def test_suite_keeps_its_tests_and_exported_names(self):
        tree = ast.parse(SUITE.read_text(encoding="utf-8"))
        suite = next(
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "CCP346ProductTest"
        )
        tests = [
            node.name
            for node in suite.body
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
        ]
        self.assertEqual(tests, EXPECTED_TESTS)
        names = top_level_names(tree)
        for name in EXPORTED_NAMES:
            with self.subTest(name=name):
                self.assertIn(name, names)
        for path in PARTS:
            with self.subTest(part=path.name):
                self.assertFalse(path.name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
