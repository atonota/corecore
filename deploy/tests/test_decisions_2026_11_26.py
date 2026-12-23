"""The 26 November 2026 decisions are written in the handoff and deployment notes (AJA-1070).

This check came from the site repository (frappesetup, tests/consistency.spec.ts). The site no
longer reads backend files (AJA-5308), so the backend notes are checked here. The site keeps the
checks of its own pages and requirements.

The note list is the list the site checked. headless-setup-wizard.md is not in this repository,
so it is not in the list. Newer notes are not bound by decision 5 here.
"""

import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
HANDOFF = BACKEND / "docs" / "handoff"
NOTES = [HANDOFF / name for name in (
    "atonota-login-platforms.md",
    "canli-deneme-listesi.md",
    "ci-security.md",
    "g38-config-layers.md",
    "g40-g41-platform-defaults.md",
    "g50-worker-sizing.md",
    "jenkins-credentials.md",
    "press-tr-extension-test.md",
    "press-upstream-proposal.md",
)] + [BACKEND / "dev" / "press" / "provisioning-handoff.md"]
ENVIRONMENTS = BACKEND / "docs" / "dagitim" / "ortamlar.md"
NO_SCHEDULE = "Geliştirme Mac'inde zamanlanmış iş kurulmaz."
SERVERS_ON = "Frappe zamanlayıcısı ve düzenli yedek sunucularda açıktır"
IPV6 = ("IPv6 ağ ayarı önce deneme sunucusunda yapılır. "
        "Sonuç doğrulanınca prod ortamına uygulanır (AJA-507).")


def read(path):
    return path.read_text(encoding="utf-8")


class Decisions20261126Tests(unittest.TestCase):
    def test_decision_5_every_note_names_the_project_group(self):
        for path in NOTES:
            with self.subTest(note=path.name):
                self.assertIn("proje Telegram grubu", read(path))

    def test_decision_1_account_owner_opens_developer_accounts(self):
        sections = read(HANDOFF / "atonota-login-platforms.md").split("\n### ")
        for platform in ("Google", "Apple", "LinkedIn"):
            with self.subTest(platform=platform):
                section = next((part for part in sections if part.startswith(platform)), None)
                self.assertIsNotNone(section)
                # The whole sentence is checked, so a reversed decision fails.
                self.assertIn(f"{platform} geliştirici hesabını hesap sorumlusu açar.", section)

    def test_decision_2_no_schedule_on_the_development_mac(self):
        for path in (ENVIRONMENTS, BACKEND / "PROJECT-RECORD.md"):
            with self.subTest(file=path.name):
                text = read(path)
                self.assertIn(NO_SCHEDULE, text)
                self.assertIn(SERVERS_ON, text)
                self.assertNotIn("Düzenli yedek yoktur", text)

    def test_decision_3_prod_holds_only_trial_data(self):
        text = read(ENVIRONMENTS)
        self.assertIn("prod ortamına yalnız deneme verisi girer.", text)
        self.assertNotRegex(text, r"(?m)^\| prod \| Gerçek müşteri \|")

    def test_decision_4_ipv6_first_on_the_trial_server(self):
        for path in (ENVIRONMENTS, HANDOFF / "canli-deneme-listesi.md"):
            with self.subTest(file=path.name):
                self.assertIn(IPV6, read(path))


if __name__ == "__main__":
    unittest.main()
