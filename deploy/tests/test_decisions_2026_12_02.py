"""The owner's server report of 2 December 2026 stays written in the environments document (AJA-5847).

The document must describe today's state without calling any environment installed, and it must
keep the two decisions: the hand-installed tenant manager is not an environment, and the placement
decision (HZ-42) replaces the four empty servers the design once assumed.

    python3 -I -m unittest discover -s deploy/tests -p test_decisions_2026_12_02.py -v
"""

import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
ENVIRONMENTS = BACKEND / "docs" / "dagitim" / "ortamlar.md"
HEADING = "## Bugünkü durum"


def today_section():
    text = ENVIRONMENTS.read_text(encoding="utf-8")
    if HEADING not in text:
        return ""
    return text.split(HEADING, 1)[1].split("\n## ", 1)[0]


class Decisions20261202Tests(unittest.TestCase):
    def test_section_is_dated_and_names_its_source(self):
        section = today_section()
        self.assertIn("2 Aralık 2026 Çarşamba", section)
        self.assertIn("AJA-5842", section)

    def test_no_environment_is_called_installed(self):
        section = today_section()
        self.assertIn("alpha, beta, rc ve prod ortamları kurulmadı.", section)
        self.assertIn("Press, Jenkins ve GitHub birbirine bağlanmadı.", section)
        self.assertIn("Jenkins'te ürünün derleme ve dağıtım işleri kurulmadı.", section)

    def test_missing_pipeline_claim_does_not_cover_pull_request_checks(self):
        section = today_section()
        self.assertNotIn("CI/CD iş akışları kurulmadı.", section)
        self.assertIn("Bu depoda pull request denetimleri GitHub'da koşar.", section)

    def test_stale_claims_are_gone(self):
        text = ENVIRONMENTS.read_text(encoding="utf-8")
        self.assertNotIn("Henüz hiçbir sunucu kurulmadı.", text)
        self.assertNotIn("| E-10 | Sunucular, Jenkins, Tailscale ve GHCR hesabı yok |", text)

    def test_hand_installed_press_is_not_an_environment(self):
        section = today_section()
        self.assertIn("### Fark 1", section)
        self.assertIn("Elle kurulan Press hiçbir ortam sayılmaz.", section)
        self.assertIn("Elle kurulan Press, Compose projesine taşınmaz.", section)
        self.assertIn("Hedef tasarım değişmez.", section)

    def test_press_opens_only_where_it_is_enabled(self):
        section = today_section()
        self.assertNotIn("Bir ortam kurulunca o ortamın Press'i sürüm paketinden açılır.", section)
        self.assertNotIn("Tasarımda Press her ortamın Compose projesinin içindedir.", section)
        self.assertIn("Press yalnız `ATONOTA_PRESS_ENABLED=1` olan ortamda açılır.", section)
        self.assertIn("Bir ortamda Press açılırsa Press sürüm paketindeki imajdan açılır.", section)

    def test_placement_decision_replaces_the_four_server_assumption(self):
        section = today_section()
        self.assertIn("### Fark 2", section)
        difference = section.split("### Fark 2", 1)[1].split("\n### ", 1)[0]
        self.assertIn("HZ-42", difference)
        self.assertIn("(#makine-yerleşimi)", difference)
        self.assertIn("ci, alpha ve beta `b3d` makinesinde çalışır.", difference)
        self.assertIn("rc ve prod mevcut Press sunucusunda çalışır.", difference)
        self.assertNotIn("Tasarım dört sunucu sayar.", section)
        self.assertNotIn("Bugün tek sunucu vardır.", section)
        self.assertNotIn("dört sunucudan biri", section)
        self.assertNotIn("Press ve Jenkins bugün aynı sunucudadır.", section)
        self.assertNotIn("Dört sunuculu yerleşim MVP bitince geçerli olur.", section)
        self.assertNotIn("Tasarımda Jenkins ürün sunucusundan ayrı durur.", section)
        self.assertNotIn("tek sunucuya rc ya da prod kurulmaz", section)

    def test_handoff_documents_follow_the_placement_decision(self):
        staging = (BACKEND / "docs" / "handoff" / "staging-server.md").read_text(encoding="utf-8")
        checklist = (BACKEND / "docs" / "handoff" / "canli-deneme-listesi.md").read_text(encoding="utf-8")
        text = ENVIRONMENTS.read_text(encoding="utf-8")
        self.assertNotIn("RC ile prod ayrı sunucularda çalışır.", staging)
        self.assertIn("RC ile prod aynı sunucuda çalışır.", staging)
        self.assertNotIn("`atonota-rc` sunucusunun", checklist)
        self.assertNotIn("| E-10 | Dört sunucu yok. Tek bir MVP test sunucusu var.", text)

    def test_jenkins_jobs_read_from_this_repository(self):
        section = today_section()
        self.assertIn("`atonota/corecore`", section)
        self.assertIn("`deploy/jenkins/`", section)

    def test_unknowns_are_listed_as_unknown(self):
        section = today_section()
        self.assertIn("### Bilinmeyenler", section)
        self.assertGreaterEqual(section.count("bilinmiyor"), 3)

    def test_section_holds_no_estimate_and_no_address(self):
        section = today_section()
        self.assertNotRegex(section, r"(?i)story point|\bhafta\b|\bsprint\b")
        self.assertNotRegex(section, r"\b\d{1,3}(\.\d{1,3}){3}\b")


if __name__ == "__main__":
    unittest.main()
