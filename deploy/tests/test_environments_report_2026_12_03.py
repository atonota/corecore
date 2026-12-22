"""The environments document follows the orchestrator's report of 3 December 2026 (AJA-6685).

Four statements of the 2 December inventory were corrected by that report. The stale
sentences must not come back, and the document keeps server addresses and secrets out.

    python3 -I -m unittest discover -s deploy/tests -p test_environments_report_2026_12_03.py -v
"""

import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
ENVIRONMENTS = BACKEND / "docs" / "dagitim" / "ortamlar.md"
HEADING = "## Bugünkü durum"

STALE_SENTENCES = (
    "Benchlerdeki verinin türü bilinmiyor.",
    "MVP test sunucusu doğrulanmadı.",
    "Bugün Jenkins'te ürün işi yoktur.",
    "Bu işleri DevOps sorumlusu proje sahibinin onayıyla yapar.",
)


def document():
    return ENVIRONMENTS.read_text(encoding="utf-8")


def today_section():
    text = document()
    if HEADING not in text:
        return ""
    return text.split(HEADING, 1)[1].split("\n## ", 1)[0]


class EnvironmentsReport20261203Tests(unittest.TestCase):
    def test_stale_sentences_are_gone(self):
        text = document()
        for sentence in STALE_SENTENCES:
            with self.subTest(sentence=sentence):
                self.assertNotIn(sentence, text)

    def test_update_is_dated_and_names_its_source(self):
        section = today_section()
        self.assertIn("3 Aralık 2026 Perşembe", section)
        self.assertIn("AJA-6679", section)

    def test_press_sites_are_trial_sites(self):
        section = today_section()
        self.assertIn("Press'te gerçek müşteri yoktur.", section)
        self.assertIn("16 etkin site deneme sitesidir.", section)
        self.assertNotIn("Benchlerdeki verinin türü | bilinmiyor", section)
        self.assertNotIn("gerçek kullanıcının işi olabilir", section)

    def test_mvp_test_server_follows_the_provider_account(self):
        section = today_section()
        self.assertIn("Hetzner hesabında dört Press sunucusu ve `b3d` vardır.", section)
        self.assertIn("Hesapta başka sunucu yoktur.", section)
        self.assertNotIn("doğrulama bekliyor", section)
        self.assertNotIn("büyük olasılıkla", section)

    def test_jenkins_state_follows_the_report(self):
        section = today_section()
        self.assertIn("Bugün Jenkins'te dört iş tanımlıdır.", section)
        self.assertIn("Derleme ajanı Jenkins'e bağlıdır.", section)
        self.assertIn("Dağıtım anahtarları Jenkins'e eklenmedi.", section)

    def test_orchestrator_owns_maintenance_and_security_work(self):
        section = today_section()
        self.assertIn("Bakım ve güvenlik işlerini orkestratör yapar.", section)

    def test_document_holds_no_address_and_no_private_host_name(self):
        text = document()
        self.assertNotRegex(text, r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
        self.assertNotRegex(text, r"(?i)\.ts\.net\b")


if __name__ == "__main__":
    unittest.main()
