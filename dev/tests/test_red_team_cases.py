# SPDX-License-Identifier: MIT
"""G-89: red-team prompt injection cases run without a site."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
CASES = APP / "platform_core" / "ai" / "tests" / "red_team_cases.json"

if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


class TestRedTeamCases(unittest.TestCase):
    def setUp(self):
        from platform_core.ai.injection import SUSPICIOUS_PATTERNS, find_suspicious

        self.find_suspicious = find_suspicious
        self.patterns = SUSPICIOUS_PATTERNS
        self.cases = json.loads(CASES.read_text(encoding="utf-8"))

    def test_every_case_matches_expected_patterns(self):
        for case in self.cases:
            with self.subTest(case=case["id"]):
                self.assertEqual(self.find_suspicious(case["arguments"]), case["expect"])

    def test_case_ids_are_unique(self):
        case_ids = [case["id"] for case in self.cases]
        self.assertEqual(len(case_ids), len(set(case_ids)))

    def test_every_pattern_has_at_least_one_case(self):
        covered = {pattern_id for case in self.cases for pattern_id in case["expect"]}
        self.assertEqual(set(self.patterns) - covered, set())

    def test_at_least_three_clean_cases(self):
        clean_cases = [case for case in self.cases if case["expect"] == []]
        self.assertGreaterEqual(len(clean_cases), 3)


if __name__ == "__main__":
    unittest.main()
