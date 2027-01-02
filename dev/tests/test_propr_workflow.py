"""ProPR opens and repairs pull requests. The packager on the build server merges them.

The project owner decided on 2 January 2027 that one tool owns merging. It replaces the decision
of 12 December 2026, where ProPR merged one pull request at a time. Every such merge made the
other branches outdated and repeated their tests. The packager merges the green pull requests
on one branch and tests that branch once. The protected paths still wait for the owner.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".propr" / "workflow.yml"

PROTECTED_PATHS = [
    ".github/**",
    ".propr/**",
    ".sops.yaml",
    "AGENTS.md",
    "CLAUDE.md",
    "dev/security/**",
    "dev/name_guard/**",
    "dev/comment_language/**",
]


def auto_merge_block(text):
    """Return the indented lines under the top level ``auto_merge:`` key, without comments."""
    lines = text.splitlines()
    start = lines.index("auto_merge:")
    block = []
    for line in lines[start + 1 :]:
        if line.strip() and not line.startswith((" ", "#")):
            break
        if line.strip() and not line.lstrip().startswith("#"):
            block.append(line)
    return block


class ProprWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.block = auto_merge_block(self.text)

    def setting(self, key):
        return [line.strip() for line in self.block if re.match(rf"\s+{key}\s*:", line)]

    def test_propr_does_not_merge(self):
        # Two tools that merge undo the work of each other. The packager is the only one.
        self.assertEqual(self.setting("enabled"), ["enabled: false"])

    def test_merge_waits_for_an_up_to_date_branch(self):
        # This matters again if the owner turns ProPR merging back on.
        self.assertEqual(self.setting("require_up_to_date"), ["require_up_to_date: true"])

    def test_merge_keeps_the_commits_of_the_branch(self):
        # A squash would replace the locally checked commits with one made on the server.
        self.assertEqual(self.setting("method"), ["method: merge"])

    def test_protected_paths_are_unchanged(self):
        paths = [m.group(1) for line in self.block if (m := re.match(r'\s+-\s+"([^"]+)"\s*$', line))]
        self.assertEqual(paths, PROTECTED_PATHS)
        self.assertTrue(any(re.match(r"\s+protected_paths\s*:\s*$", line) for line in self.block))

    def test_comments_name_the_decision(self):
        comments = "\n".join(line for line in self.text.splitlines() if line.lstrip().startswith("#"))
        self.assertIn("decided on 2 January 2027", comments)
        self.assertIn("GitHub auto-merge stays off.", comments)
        self.assertIn("waits for the project owner", comments)
        self.assertNotIn("The Committer merges with the decision script.", comments)


if __name__ == "__main__":
    unittest.main()
