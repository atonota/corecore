# SPDX-License-Identifier: MIT
"""CC-P356: translations follow the translation glossary.

The dev-tests job in GitHub CI runs this file. The first test checks every translation
file in the repository, so a wrong term or a translated brand name fails CI.
CC-P356-A: a translation with an unapproved term fails the check.
CC-P356-B: a translation that translates a brand name fails the check.
"""

import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "dev/check_terminology.py"
sys.path.insert(0, str(ROOT / "dev"))

import check_terminology  # noqa: E402


class TerminologyCheckTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.folder = Path(workspace.name)

    def write(self, name: str, text: str) -> Path:
        path = self.folder / name
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        return path

    def run_checker(self, *files: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(CHECKER), *map(str, files)],
            capture_output=True,
            text=True,
            cwd=ROOT,
            check=False,
        )

    def test_repository_translations_follow_glossary(self):
        files = check_terminology.translation_files()
        self.assertTrue(any(path.suffix == ".csv" for path in files))
        self.assertTrue(any(path.suffix == ".po" for path in files))
        checked = self.run_checker()
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_glossary_keeps_approved_forms_and_untranslated_names_apart(self):
        glossary = check_terminology.load_glossary()
        self.assertTrue(glossary.terms)
        self.assertTrue(all(term.approved.get("tr") for term in glossary.terms))
        self.assertIn("Keycloak", glossary.protected)
        self.assertIn("corecore", glossary.protected)
        self.assertIn("bench", glossary.protected)

    def test_cc_p356_a_unapproved_term_fails(self):
        csv_file = self.write("tr.csv", "Customer Name,Alıcı Adı,\n")
        checked = self.run_checker(csv_file)
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("tr.csv:1: term 'Customer' needs an approved tr form: müşteri", checked.stdout)

        rejected = self.write("tr.po", 'msgid "Email Address"\nmsgstr "Eposta adresi"\n')
        checked = self.run_checker(rejected)
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("uses the rejected form 'eposta'", checked.stdout)

    def test_cc_p356_b_translated_brand_fails(self):
        csv_file = self.write("tr.csv", "Sign in with Keycloak,Anahtar Pelerini ile giriş yapın,\n")
        checked = self.run_checker(csv_file)
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("tr.csv:1: 'Keycloak' must not be translated", checked.stdout)

        po_file = self.write(
            "tr.po",
            """\
            msgid ""
            msgstr "Language: tr\\n"

            msgid "You have a corecore "
            "account."
            msgstr "Çekirdekçekirdek hesabınız var."
            """,
        )
        checked = self.run_checker(po_file)
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("tr.po:4: 'corecore' must not be translated", checked.stdout)

    def test_approved_forms_with_turkish_suffixes_pass(self):
        csv_file = self.write(
            "tr.csv",
            """\
            Customer Name,Müşterinin Adı,
            Send the email to the reseller.,E-postayı bayiye gönderin.,
            Sign in with Keycloak,Keycloak ile giriş yapın,
            Run bench migrate.,bench migrate komutunu çalıştırın.,
            Read outbound_email_secret.,outbound_email_secret değerini okuyun.,
            """,
        )
        checked = self.run_checker(csv_file)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)


if __name__ == "__main__":
    unittest.main()
