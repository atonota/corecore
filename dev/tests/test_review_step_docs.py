"""Process docs must describe the ProPR `/review` step before QA (AJA-2159).

Customer decision, 28 November 2026 (AJA-2151, AJA-1800 rule 4): every PR
gets a `/review` comment, the ProPR review finishes, the developer fixes the
findings, and only then QA starts.

ProPR only handles labelled PRs, so the `propr` label must be added before
the `/review` comment (PM decision on AJA-2159, 28 November 2026).

The review template on main says this repository is not linked to ProPR for
merging and only the Committer merges (kurallar.md 1.0.2, AJA-3184). So the
`/review` step lives in the definition of done only, and that document must
follow the same merge rule as the template (AJA-3388).

    python3 -B -m unittest dev/tests/test_review_step_docs.py
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STANDARDS = ROOT / "docs" / "standards"
DEFINITION_OF_DONE = STANDARDS / "definition-of-done.md"
REVIEW_TEMPLATE = STANDARDS / "review-template.md"

# The label step comes first, then the four steps of AJA-1800 rule 4.
ORDERED_STEPS = (
    "`propr` etiketini ekler",
    "`/review` yorumu yazar",
    "ProPR incelemesi biter",
    "Geliştirici bulguları düzeltir",
    "QA bundan sonra başlar",
)
QA_RETURN_RULE = "PR'da `/review` yorumu yoksa QA işi geliştiriciye geri verir"
LABEL_RULE = "`/review` yorumundan önce PR'a `propr` etiketi eklenir"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class ReviewStepOrderMixin:
    path: Path

    def setUp(self):
        self.text = _read(self.path)

    def test_steps_in_order(self):
        positions = []
        for step in ORDERED_STEPS:
            self.assertIn(step, self.text, f"{self.path.name}: missing step {step!r}")
            positions.append(self.text.index(step))
        self.assertEqual(positions, sorted(positions), f"{self.path.name}: steps out of order")

    def test_qa_returns_work_without_review(self):
        self.assertIn(QA_RETURN_RULE, self.text)

    def test_label_comes_before_review_comment(self):
        self.assertIn(LABEL_RULE, self.text)


class DefinitionOfDoneTest(ReviewStepOrderMixin, unittest.TestCase):
    path = DEFINITION_OF_DONE

    def test_qa_checks_propr_review_result(self):
        self.assertIn("QA, PR'da ProPR inceleme sonucunu da arar.", self.text)
        self.assertIn(
            "İnceleme sonucu yoksa QA işi geliştiriciye geri verir.", self.text
        )

    def test_committer_labels_pr_after_qa_passes(self):
        self.assertIn(
            "QA geçince Committer PR'ı inceler ve `auto-merge` etiketini koyar.",
            self.text,
        )


class DefinitionOfDoneMergeRuleTest(unittest.TestCase):
    """AJA-3388: the merge section matches review-template.md and kurallar.md 1.0.2."""

    def setUp(self):
        self.text = _read(DEFINITION_OF_DONE)

    def test_old_no_gh_merge_rule_is_gone(self):
        self.assertNotIn("`gh pr merge` ile birleştirmez", self.text)
        self.assertNotIn("ProPR, PR'ı birleştirir", self.text)
        self.assertNotIn("ProPR PR'ı birleştirir", self.text)

    def test_only_the_committer_merges_with_the_script_command(self):
        self.assertIn("Yalnız Committer birleştirir.", self.text)
        self.assertIn("Committer karar betiğinin yazdığı komutu aynen çalıştırır.", self.text)
        self.assertIn(
            "python3 -I /Users/w6x/Documents/metaops/birlestirme/pr_karar.py <sahip/depo> --pr <numara>",
            self.text,
        )
        self.assertIn("GitHub'ın \"Update branch\" düğmesi kullanılmaz.", self.text)
        self.assertIn("`kurallar.md` 1.0.2", self.text)

    def test_propr_only_reviews_here(self):
        self.assertIn("Bu depoda ProPR yalnız inceleme yapar.", self.text)

    def test_template_keeps_its_own_merge_rule(self):
        # The template is not changed by this branch; it must not gain the /review step.
        template = _read(REVIEW_TEMPLATE)
        self.assertIn("Bu depo ProPR'a bağlı değildir.", template)
        self.assertIn("Yalnız Committer birleştirir.", template)


if __name__ == "__main__":
    unittest.main()
