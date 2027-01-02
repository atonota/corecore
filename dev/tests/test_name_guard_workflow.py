# SPDX-License-Identifier: MIT
"""The name guard run of a new pull request must not cancel another one.

Opening a pull request and editing its title or body start two runs at the same commit. The cancelled
run stays on the commit next to the successful one. The automatic merge reads it as a missing check.
"""

import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/name-guard.yml"


class NameGuardWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    def test_runs_never_cancel_each_other(self):
        # A concurrency group also cancels waiting runs, even without `cancel-in-progress`.
        self.assertNotIn("concurrency", self.workflow)
        for name, job in self.workflow["jobs"].items():
            self.assertNotIn("concurrency", job, name)

    def test_a_changed_title_is_checked_again(self):
        # PyYAML reads the key `on` as True.
        events = self.workflow[True]["pull_request"]["types"]
        self.assertLessEqual({"opened", "edited", "synchronize", "reopened"}, set(events))


if __name__ == "__main__":
    unittest.main()
