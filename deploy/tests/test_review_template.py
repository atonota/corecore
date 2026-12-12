"""The review template and the project record moved from frappesetup (AJA-1674).

Source pull requests: karacaismail/frappesetup #68 and #71. The text stays the same as the
source. Only the paths change. These tests run with the standard library only:

    python3 -I -m unittest discover -s deploy/tests
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "docs" / "standards" / "review-template.md"
RECORD = ROOT / "PROJECT-RECORD.md"


def read(path):
    return path.read_text(encoding="utf-8")


class CommitIdentityTests(unittest.TestCase):
    """frappesetup #68: the Committer merges and every commit identity is karacaismail (D-17, K-62)."""

    def test_project_record_has_decision_d17(self):
        text = read(RECORD)
        self.assertIn(
            "- **D-17. Committer karar betiğinin yazdığı komutla birleştirir. "
            "ProPR'ın commit kimliği `karacaismail` olur.**",
            text,
        )
        self.assertIn("- `PROPR_AGENT_COMMIT_AUTHOR_NAME=karacaismail`", text)
        self.assertIn(
            "- `PROPR_AGENT_COMMIT_AUTHOR_EMAIL=35493655+karacaismail@users.noreply.github.com`",
            text,
        )
        self.assertIn("Adım `docs/standards/review-template.md` dosyasındadır.", text)
        # D-17 sits right after D-16 and before the orchestrator defaults.
        self.assertLess(text.index("- **D-16."), text.index("- **D-17."))
        self.assertLess(text.index("- **D-17."), text.index("## Orkestratörün seçtiği varsayılanlar"))

    def test_review_template_has_the_commit_identity_step(self):
        text = read(TEMPLATE)
        self.assertIn(
            "11. Committer her PR'da commit kimliğini denetler. Bu adım ProPR kuralının gereğidir. "
            "Kural `PROJECT-RECORD.md` dosyasındadır.",
            text,
        )
        self.assertIn("Kimliği şu komutla görün: `git log --format='%h %an %cn' <ana dal>..<PR dalı>`.", text)
        self.assertIn("Başka bir kimlik varsa dal birleşmez. Committer işi gerekçesiyle geri verir.", text)
        self.assertNotIn("backend/PROJECT-RECORD.md", text)


class MergeRuleTests(unittest.TestCase):
    """AJA-3040: only the Committer merges (kurallar.md 1.0.2 since AJA-3184)."""

    def test_old_no_gh_merge_rule_is_gone(self):
        text = read(TEMPLATE)
        self.assertNotIn("`gh pr merge` ile birleştirmez", text)
        self.assertNotIn("`gh pr merge` ile birleştirmeyin", text)
        self.assertNotIn("PR'ı ProPR birleştirir.", text)

    def test_only_the_committer_merges(self):
        text = read(TEMPLATE)
        self.assertIn("Yalnız Committer birleştirir.", text)
        self.assertIn("Committer karar betiğinin yazdığı komutu aynen çalıştırır.", text)
        self.assertIn(
            "python3 -I <metaops>/birlestirme/pr_karar.py <sahip/depo> --pr <numara>",
            text,
        )
        self.assertIn("GitHub'ın \"Update branch\" düğmesi kullanılmaz.", text)


class BackendCiNoteTests(unittest.TestCase):
    """AJA-3040: the CI note matches AJA-1528. CI is on main since PR 32."""

    def test_ci_note_matches_aja1528(self):
        text = read(TEMPLATE)
        self.assertNotIn("Backend deposunda CI henüz yoktur.", text)
        self.assertIn("Backend deposunda CI vardır. CI her PR'da koşar.", text)
        self.assertIn("Toplayıcı denetimin adı `build-and-test` olur.", text)
        self.assertIn("CI kırmızıyken ya da sürerken PR birleşmez.", text)
        self.assertIn("CI işi AJA-1528 kapsamındadır.", text)


class AutoMergeLabelTests(unittest.TestCase):
    """frappesetup #71: the auto-merge label goes on only after approval; backend has no CI yet."""

    def test_review_template_has_the_auto_merge_section(self):
        text = read(TEMPLATE)
        self.assertIn("## `auto-merge` etiketi", text)
        self.assertIn("Etiket, PR'a konan kısa bir işarettir.", text)
        self.assertIn("1. QA PR'ı dener. QA geçince Committer PR'ı inceler.", text)
        self.assertIn("2. Committer onay verince PR'a `auto-merge` etiketi koyar.", text)
        self.assertIn("Etiket QA ve Committer onayından önce konmaz.", text)
        self.assertIn("3. Etiket kabulün işaretidir. Yeni commit gelince kabul düşer.", text)
        # The section sits between the 7 step flow and the merge gate note, as in the source.
        self.assertLess(text.index("Hiçbir ajan `main` dalına doğrudan push etmez."), text.index("## `auto-merge` etiketi"))
        self.assertLess(text.index("## `auto-merge` etiketi"), text.index("Birleştirme kapıları birleştirmenin parçasıdır."))
        # Paperclip issue links do not work in this repository (same rule as PR 11).
        self.assertNotIn("(/AJA/issues/", text)


class ReviewRoundRuleTests(unittest.TestCase):
    """AJA-7101: the template carries review round rules R-1 and R-2 (kurallar.md 1.2.9)."""

    def test_template_has_the_round_rules_section(self):
        text = read(TEMPLATE)
        self.assertIn("## İnceleme turu kuralları", text)
        self.assertIn("Bu bölüm `kurallar.md` 1.2.9 sürümünden gelir.", text)
        # The section sits after the QA check and before the merge rule.
        self.assertLess(text.index("### QA öncesi kontrol"), text.index("## İnceleme turu kuralları"))
        self.assertLess(text.index("## İnceleme turu kuralları"), text.index("## Birleştirme kuralı"))

    def test_rule_r2_collects_the_fixes(self):
        text = read(TEMPLATE)
        self.assertIn("### R-2. Düzeltmeler toplanır", text)
        self.assertIn("1. Geliştirici bir turun bulgularını birlikte düzeltir.", text)
        self.assertIn("2. Aynı commit için yeniden inceleme başlatılmaz.", text)
        self.assertIn("Geliştirici her gönderimden sonra yeni inceleme istemez.", text)

    def test_rule_r1_limits_the_rounds(self):
        text = read(TEMPLATE)
        self.assertIn("### R-1. İnceleme turu sınırı", text)
        self.assertIn("Üçüncü turda yalnız P3 bulgusu kalırsa yeni tur açılmaz.", text)
        self.assertIn("Geliştirici bu bulguları ayrı işe yazar.", text)
        self.assertIn("Dördüncü turda ciddi bulgu sürerse \"Team SAFe RTE\" engeli inceler.", text)

    def test_template_names_the_round_check_command(self):
        text = read(TEMPLATE)
        self.assertIn(
            "python3 -I <metaops>/birlestirme/pr_karar.py review <sahip/depo> --pr <numara>",
            text,
        )
        self.assertIn("Komut inceleme başlatmaz.", text)


STANDARDS = ROOT / "docs" / "standards"
LINK = re.compile(r"\]\(([^)\s]+)\)")


class StandardsAccuracyTests(unittest.TestCase):
    """AJA-3184: the process documents fit this repository (Committer review of PR 19)."""

    def documents(self):
        return sorted(STANDARDS.glob("*.md"))

    def test_every_relative_link_points_to_a_file_in_the_repo(self):
        broken = []
        for doc in self.documents():
            for target in LINK.findall(read(doc)):
                if "://" in target or target.startswith(("#", "mailto:")):
                    continue
                path = target.split("#", 1)[0]
                if path and not (doc.parent / path).resolve().is_file():
                    broken.append(f"{doc.name}: {target}")
        self.assertEqual(broken, [])

    def test_no_frappesetup_site_commands_or_files(self):
        for doc in self.documents():
            text = read(doc)
            for word in ("npm run", "tests/consistency.spec.ts", "test:e2e"):
                self.assertNotIn(word, text, f"{doc.name} names {word!r}")

    def test_review_template_names_commands_that_exist_here(self):
        text = read(TEMPLATE)
        self.assertIn("python3 -I -m unittest discover -s deploy/tests -p test_review_template.py", text)
        self.assertTrue((ROOT / "deploy" / "tests" / "test_review_template.py").is_file())

    def test_documents_do_not_hand_the_merge_to_propr(self):
        for doc in self.documents():
            text = read(doc)
            self.assertNotIn("PR'ı ProPR birleştirir", text, doc.name)
            self.assertNotIn("ProPR PR'ı birleştirir", text, doc.name)
            self.assertNotIn("ProPR bu PR'ı birleştirmez", text, doc.name)
        rule_change_guide = read(STANDARDS / "rule-change-process.md")
        self.assertIn("Bu depo ProPR incelemesini kullanır.", rule_change_guide)
        self.assertIn("Committer PR'ı karar betiğinin yazdığı komutla birleştirir.", rule_change_guide)

    def test_propr_review_finishes_before_qa(self):
        text = read(TEMPLATE)
        flow = text.split("## Standart akış", 1)[1].split("## ", 1)[0]
        steps = (
            "PR'a `propr` etiketini ekler.",
            "PR'a `/review` yorumu yazar.",
            "İnceleme sonucu PR'da görünür.",
            "Geliştirici bulguları düzeltir.",
            "QA bundan sonra başlar.",
        )
        cursor = 0
        for step in steps:
            offset = flow.find(step, cursor)
            self.assertNotEqual(offset, -1, f"Missing or out of order: {step}")
            cursor = offset + len(step)
        self.assertIn(
            "- [ ] PR'a `/review` yorumu yazıldı ve ProPR incelemesi bitti.",
            text,
        )
        self.assertIn("Geliştirici bir bulguyu düzeltmezse nedenini PR'a yazar.", text)
        self.assertNotIn("Bu depo ProPR'a bağlı değildir.", text)

    def test_d17_gives_review_to_propr_and_merge_to_committer(self):
        decision = read(RECORD).split("- **D-17.", 1)[1].split("\n## ", 1)[0]
        self.assertIn("ProPR, `/review` yorumuyla incelemeyi başlatır.", decision)
        self.assertIn("Committer karar betiğinin yazdığı komutla birleştirir.", decision)
        self.assertNotIn("Bu depo ProPR'a bağlı değildir.", decision)
        self.assertNotIn("PR'ları ProPR birleştirir", decision)

    def test_template_names_the_current_rule_file_version(self):
        text = read(TEMPLATE)
        self.assertIn("Bu bölüm `kurallar.md` 1.0.2 sürümünden gelir.", text)
        self.assertNotIn("1.0.1 sürümünden", text)


if __name__ == "__main__":
    unittest.main()
