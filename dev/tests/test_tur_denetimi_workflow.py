# SPDX-License-Identifier: MIT
"""Check that the shared pull request type check is called safely at one fixed commit."""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "tur-denetimi.yml"


class SharedTypeCheckCall(unittest.TestCase):
    def setUp(self):
        lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
        self.text = "\n".join(line for line in lines if not line.lstrip().startswith("#"))

    def test_call_and_code_use_the_same_full_commit(self):
        uses = re.findall(r"(?m)^\s*uses:\s*(\S+)$", self.text)
        refs = re.findall(r"(?m)^\s*metaops-ref:\s*(\S+)$", self.text)
        self.assertEqual(len(uses), 1)
        path, _, sha = uses[0].partition("@")
        self.assertEqual(path, "atonota/metaops/.github/workflows/tur-denetimi.yml")
        self.assertRegex(sha, r"\A[0-9a-f]{40}\Z")
        self.assertEqual(refs, [sha])

    def test_uses_the_event_that_github_allows(self):
        self.assertRegex(self.text, r"(?m)^on:\n  pull_request:$")
        self.assertNotIn("pull_request_target", self.text)

    def test_title_and_description_edits_do_not_start_it(self):
        self.assertIn("types: [opened, reopened, synchronize]", self.text)

    def test_nothing_from_the_pull_request_runs(self):
        self.assertNotIn("steps:", self.text)
        self.assertNotIn("run:", self.text)
        self.assertNotIn("secrets", self.text)


if __name__ == "__main__":
    unittest.main()
