# SPDX-License-Identifier: MIT
"""CC-P754: every one of the 17 reference rows meets the medium threshold on its own."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
SPEC = importlib.util.spec_from_file_location("reference_maturity", DEV / "reference_maturity.py")
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)

SAMPLE_TESTS = """import unittest


class Flow(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)

    def test_fail(self):
        self.assertTrue(True)

    @unittest.skip("not ready")
    def test_skipped(self):
        self.assertTrue(True)
"""


def junit(outcomes: dict[str, str]) -> str:
    """A JUnit file as `bench run-tests --junit-xml-output` writes it for apps.sample.test_flow."""
    cases = []
    for name, outcome in outcomes.items():
        inner = {"passed": "", "failed": "<failure message='boom'/>", "skipped": "<skipped/>"}[outcome]
        cases.append(f"<testcase classname='sample.test_flow.Flow' name='{name}'>{inner}</testcase>")
    return (
        "<testsuites><testsuite name='run' timestamp='2026-12-31T06:00:00'>"
        + "".join(cases)
        + "</testsuite></testsuites>"
    )


class ReferenceMaturityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "apps/sample").mkdir(parents=True)
        (self.root / "apps/sample/test_flow.py").write_text(SAMPLE_TESTS, encoding="utf-8")

    def policy(self, test: str = "test_ok", **overrides: str) -> dict:
        """Every row proves every criterion with `test`; `overrides` maps a row to another test."""
        rows = {}
        for row in CHECKER.REFERENCES:
            name = overrides.get(row, test)
            evidence = [f"apps/sample/test_flow.py::Flow::{name}"] if name else []
            rows[row] = {"evidence": dict.fromkeys(CHECKER.CRITERIA, evidence)}
        return {"rows": rows}

    def run_report(self, policy: dict, outcomes: dict, profile: str = "real") -> dict:
        path = self.root / "junit.xml"
        path.write_text(junit(outcomes), encoding="utf-8")
        return CHECKER.report(self.root, policy, path, "corecore 1.4.0 / frappe 16.2.0", profile)

    def test_success_fixture_meets_the_medium_threshold_in_all_17_rows(self):
        decision = self.run_report(self.policy(), {"test_ok": "passed"})
        self.assertEqual(decision["medium"], "met")
        self.assertEqual(len(decision["rows"]), 17)
        row = decision["rows"]["shopify"]
        self.assertEqual(row["result"], "passed")
        self.assertEqual(row["tried_version"], "corecore 1.4.0 / frappe 16.2.0")
        self.assertEqual(row["date"], "2026-12-31T06:00:00")
        self.assertIsNone(row["failure_scenario"])
        self.assertEqual(
            {test["criterion"] for test in row["tests"]}, set(CHECKER.CRITERIA)
        )
        self.assertEqual(row["tests"][0]["outcome"], "passed")

    def test_missing_fixture_leaves_one_row_unverified_and_fails_the_target(self):
        decision = self.run_report(self.policy(odoo=""), {"test_ok": "passed"})
        self.assertEqual(decision["medium"], "not_met")
        self.assertEqual(decision["rows"]["odoo"]["result"], "unverified")
        self.assertIn("main_flow has no test", decision["rows"]["odoo"]["failure_scenario"])
        self.assertEqual(decision["counts"], {"passed": 16, "unverified": 1, "below_threshold": 0})

    def test_failed_fixture_puts_one_row_below_threshold_without_averaging(self):
        outcomes = {"test_ok": "passed", "test_fail": "failed"}
        decision = self.run_report(self.policy(mattermost="test_fail"), outcomes)
        self.assertEqual(decision["medium"], "not_met")
        self.assertEqual(decision["rows"]["mattermost"]["result"], "below_threshold")
        self.assertIn("failed", decision["rows"]["mattermost"]["failure_scenario"])
        self.assertEqual(decision["rows"]["figma"]["result"], "passed")

    def test_skipped_or_unrun_tests_are_not_success(self):
        decision = self.run_report(self.policy(figma="test_skipped"), {"test_ok": "passed"})
        self.assertEqual(decision["rows"]["figma"]["result"], "unverified")
        self.assertIn("skipped", decision["rows"]["figma"]["failure_scenario"])
        decision = self.run_report(self.policy(), {"test_ok": "skipped"})
        self.assertEqual(decision["counts"]["unverified"], 17)
        decision = self.run_report(self.policy(jira="test_fail"), {"test_ok": "passed"})
        self.assertIn("did not run", decision["rows"]["jira"]["failure_scenario"])

    def test_backlog_pr_and_fake_only_runs_are_not_evidence(self):
        policy = self.policy()
        policy["rows"]["wordpress"]["evidence"]["main_flow"] = ["Backlog CC-P749"]
        policy["rows"]["typo3"]["evidence"]["main_flow"] = ["https://github.com/atonota/corecore/pull/1"]
        policy["rows"]["joomla"]["result"] = "passed"
        decision = self.run_report(policy, {"test_ok": "passed"})
        self.assertEqual(decision["rows"]["wordpress"]["result"], "unverified")
        self.assertEqual(decision["rows"]["typo3"]["result"], "unverified")
        self.assertEqual(decision["rows"]["joomla"]["result"], "unverified")
        self.assertIn("hand-written", decision["rows"]["joomla"]["failure_scenario"])
        decision = self.run_report(self.policy(), {"test_ok": "passed"}, profile="fake")
        self.assertEqual(decision["medium"], "not_met")
        self.assertIn("fake", decision["rows"]["shopify"]["failure_scenario"])

    def test_a_junit_file_with_an_entity_is_refused_as_no_run(self):
        path = self.root / "junit.xml"
        path.write_text("<!DOCTYPE x [<!ENTITY e 'x'>]>" + junit({"test_ok": "passed"}), encoding="utf-8")
        self.assertEqual(CHECKER.junit_outcomes(path), ({}, None))
        self.assertEqual(CHECKER.junit_outcomes(self.root / "junit.xml.missing"), ({}, None))

    def test_repository_rows_cover_the_17_references_and_report_the_gap(self):
        policy = json.loads((DEV / "reference_maturity.json").read_text(encoding="utf-8"))
        self.assertEqual(set(policy["rows"]), set(CHECKER.REFERENCES))
        self.assertEqual(len(CHECKER.REFERENCES), 17)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = CHECKER.main(["--junit", str(self.root / "absent.xml"), "--tried-version", "none"])
        decision = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(decision["medium"], "not_met")
        self.assertEqual(sum(decision["counts"].values()), 17)


if __name__ == "__main__":
    unittest.main()
