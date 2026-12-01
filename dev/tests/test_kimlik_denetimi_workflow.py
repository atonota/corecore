"""Check that this repository calls the shared identity audit at one fixed metaops commit.

The audit (rules K-07 and K-08) lives in karacaismail/metaops. This repository only calls it.
The call must name a full commit SHA, never a branch or a tag, and must pass the same SHA as
`metaops-ref`, so the workflow file and the audit code come from the same commit (AJA-3262).

Run from the repository root:
    python3 -I -m unittest discover -s dev/tests -p test_kimlik_denetimi_workflow.py
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "kimlik-denetimi.yml"
SHARED = "karacaismail/metaops/.github/workflows/kimlik-denetimi.yml"

USES = re.compile(r"^\s*uses:\s*(\S+)\s*(?:#.*)?$", re.MULTILINE)
METAOPS_REF = re.compile(r"^\s*metaops-ref:\s*(\S+)\s*(?:#.*)?$", re.MULTILINE)
FULL_SHA = re.compile(r"[0-9a-f]{40}")


def code_lines(text):
    """Return the workflow text without comment-only lines."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


class SharedIdentityAuditCall(unittest.TestCase):
    def setUp(self):
        self.assertTrue(WORKFLOW.is_file(), f"{WORKFLOW.relative_to(ROOT)} is missing")
        self.text = code_lines(WORKFLOW.read_text(encoding="utf-8"))

    def test_calls_the_shared_workflow_once_at_a_full_commit_sha(self):
        uses = USES.findall(self.text)
        self.assertEqual(len(uses), 1, "the file must hold exactly one `uses:` line")
        path, _, ref = uses[0].partition("@")
        self.assertEqual(path, SHARED)
        self.assertRegex(ref, FULL_SHA, "the call must name a full commit SHA")
        self.assertEqual(len(ref), 40, "the call must name a full commit SHA")

    def test_metaops_ref_is_the_same_commit_as_the_call(self):
        uses = USES.findall(self.text)
        refs = METAOPS_REF.findall(self.text)
        self.assertEqual(len(refs), 1, "the file must pass `metaops-ref` exactly once")
        self.assertEqual(refs[0].strip("'\""), uses[0].partition("@")[2])

    def test_runs_on_pull_requests_only(self):
        self.assertRegex(self.text, r"(?m)^on:\n  pull_request:\s*$")
        self.assertNotIn("pull_request_target", self.text)
        self.assertNotRegex(self.text, r"(?m)^\s*(push|schedule|workflow_dispatch):")

    def test_token_is_read_only_and_no_secret_is_passed(self):
        permissions = re.findall(r"(?m)^\s+([a-z-]+):\s*(read|write|none)\s*$", self.text)
        self.assertEqual(
            sorted(set(permissions)), [("contents", "read"), ("pull-requests", "read")]
        )
        self.assertNotIn("secrets", self.text)


if __name__ == "__main__":
    unittest.main()
