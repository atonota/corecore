"""Backend guidance must describe the PR and ProPR merge flow (AJA-1508, AJA-1673).

Moved from frappesetup PR 77. In this repository work enters `main` through a PR.

    python3 -I -m unittest discover -s dev/tests -p test_branch_flow_docs.py
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDES = ("AGENTS.md", "CLAUDE.md")
DOCS = GUIDES + ("PROJECT-RECORD.md",)

# Sentences that said the branch stays local or that the orchestrator merges.
STALE = (
    re.compile(r"Push yapmayın\. Pull request açmayın"),
    re.compile(r"Push, pull request ve canlıya yükleme bu turda yapılmaz"),
    re.compile(r"Dalları orkestratör birleştirir"),
    re.compile(r"Orkestratör dalınızı inceler ve birleştirir"),
    re.compile(r"backend[^.\n]*GitHub'a gitmez"),
    re.compile(r"orkestratör birleştirir", re.IGNORECASE),
    re.compile(r"Orkestratör betiği kendi dalınızda çalıştırmanızı isteyecek"),
    re.compile(r"orkestratör değeri `enforce` yapar", re.IGNORECASE),
)


class BranchFlowDocsTests(unittest.TestCase):
    def test_documents_sit_at_the_root(self):
        self.assertFalse((ROOT / "backend").exists())
        for name in DOCS:
            with self.subTest(doc=name):
                self.assertTrue((ROOT / name).is_file())

    def test_no_document_says_the_branch_stays_local(self):
        for name in DOCS:
            text = (ROOT / name).read_text(encoding="utf-8")
            for pattern in STALE:
                with self.subTest(doc=name, pattern=pattern.pattern):
                    self.assertIsNone(pattern.search(text))

    def test_documents_name_the_pr_and_propr_rule(self):
        for name in DOCS:
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(doc=name):
                self.assertIn("`main` dalına PR", text)
                self.assertIn("PR'ı ProPR birleştirir", text)

    def test_documents_forbid_direct_push(self):
        for name in DOCS:
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(doc=name):
                self.assertIn("Hiçbir ajan `main` dalına doğrudan push etmez", text)

    def test_record_keeps_the_old_history_note(self):
        text = (ROOT / "PROJECT-RECORD.md").read_text(encoding="utf-8")
        self.assertIn("`58e8dbc` kaydı bu depoda yoktur", text)

    def test_record_gives_post_merge_checks_to_ci(self):
        text = (ROOT / "PROJECT-RECORD.md").read_text(encoding="utf-8")
        o33 = next(line for line in text.splitlines() if line.startswith("- **O-33."))
        self.assertIn("GitHub CI", o33)
        self.assertNotIn("orkestratör kapıları", o33)

    def test_record_o34_rules_skip_the_old_backend_branch(self):
        text = (ROOT / "PROJECT-RECORD.md").read_text(encoding="utf-8")
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("- **O-34."))
        rules = []
        for line in lines[start + 1 :]:
            if not line.startswith("  - "):
                break
            rules.append(line)
        self.assertTrue(rules)
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertNotIn("`backend` dalı", rule)

    def test_guides_give_the_merge_rule(self):
        for name in GUIDES:
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(doc=name):
                self.assertIn("ProPR, testi geçen ve güncel olan PR'ı kendisi birleştirir.", text)
                self.assertIn("Korunan dosyayı değiştiren PR'ı proje sahibi birleştirir.", text)
                self.assertIn("Hiçbir ajan `gh pr merge` komutunu kullanmaz.", text)
                self.assertNotIn("karar betiğinin yazdığı `gh` komutunu çalıştırır", text)

    def test_guides_explain_po(self):
        for name in GUIDES:
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(doc=name):
                first = re.search(r"\bPO\b", text)
                self.assertIsNotNone(first)
                self.assertTrue(text.startswith("PO (ürün sahibi)", first.start()))

    def test_direct_product_work_has_no_scheduler_prerequisite(self):
        for name in GUIDES:
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("İş kuyruğu zorunlu değildir.", text)
            self.assertIn("platform_core.sdk.test_sdk", text)
            self.assertNotIn("tests/consistency.spec.ts", text)
            self.assertNotIn("Pane panelinde", text)

    def test_guides_stay_identical(self):
        self.assertEqual(
            (ROOT / "AGENTS.md").read_text(encoding="utf-8"),
            (ROOT / "CLAUDE.md").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
