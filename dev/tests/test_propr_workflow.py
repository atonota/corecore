"""ProPR must not set up GitHub auto-merge in this repository (AJA-7367).

GitHub auto-merge was switched off on 8 December 2026. The Committer merges with the
decision script. The rule file must say the same, and it must keep its protected paths.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".propr" / "workflow.yml"

PROTECTED_PATHS = [".github/**", ".propr/**"]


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

    def test_auto_merge_is_disabled(self):
        enabled = [line.strip() for line in self.block if re.match(r"\s+enabled\s*:", line)]
        self.assertEqual(enabled, ["enabled: false"])

    def test_protected_paths_are_unchanged(self):
        paths = [m.group(1) for line in self.block if (m := re.match(r'\s+-\s+"([^"]+)"\s*$', line))]
        self.assertEqual(paths, PROTECTED_PATHS)
        self.assertTrue(any(re.match(r"\s+protected_paths\s*:\s*$", line) for line in self.block))

    def test_comments_do_not_promise_auto_merge(self):
        comments = "\n".join(line for line in self.text.splitlines() if line.lstrip().startswith("#"))
        # The old header said that ProPR sets up GitHub auto-merge on labelled pull requests.
        self.assertNotIn("otomatik birleştirmesini kurar", comments)
        self.assertNotRegex(comments, r"(?i)\b(sets up|enables|turns on) (GitHub )?auto-merge")
        self.assertIn("ProPR does not set up auto-merge.", comments)
        self.assertIn("The Committer merges with the decision script.", comments)


if __name__ == "__main__":
    unittest.main()
