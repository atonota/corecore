# SPDX-License-Identifier: MIT
"""CC-P356: translations follow the translation glossary.

The dev-tests job in GitHub CI runs this file. The first test checks every translation
file in the repository, so a wrong term or a translated brand name fails CI.
CC-P356-A: a translation with an unapproved term fails the check.
CC-P356-B: a translation that translates a brand name fails the check.
"""

import contextlib
import importlib.util
import io
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "dev/check_terminology.py"

# The dev folder holds a "press" folder. Adding dev to sys.path would hide the Press test stubs.
_spec = importlib.util.spec_from_file_location("check_terminology", CHECKER)
check_terminology = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_terminology)


class TerminologyCheckTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.folder = Path(workspace.name)

    def write(self, name: str, text: str) -> Path:
        path = self.folder / name
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        return path

    def run_checker(self, *files: Path) -> tuple[int, str]:
        """Run the command-line entry point that CI uses and return its exit code and output."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = check_terminology.main([str(path) for path in files])
        return code, output.getvalue()

    def test_repository_translations_follow_glossary(self):
        files = check_terminology.translation_files()
        self.assertIn(check_terminology.ROOT / "apps/platform_core/platform_core/locale/tr.po", files)
        self.assertTrue(any(path.suffix == ".po" for path in files))
        code, output = self.run_checker()
        self.assertEqual(code, 0, output)

    def test_glossary_keeps_approved_forms_and_untranslated_names_apart(self):
        glossary = check_terminology.load_glossary()
        self.assertTrue(glossary.terms)
        self.assertTrue(all(term.approved.get("tr") for term in glossary.terms))
        self.assertIn("Keycloak", glossary.protected)
        self.assertIn("corecore", glossary.protected)
        self.assertIn("bench", glossary.protected)
        for name in check_terminology.brand_names():
            self.assertIn(name, glossary.protected)

    def test_cc_p356_a_unapproved_term_fails(self):
        csv_file = self.write("tr.csv", "Customer Name,Alıcı Adı,\n")
        code, output = self.run_checker(csv_file)
        self.assertEqual(code, 1, output)
        self.assertIn("tr.csv:1: term 'Customer' needs an approved tr form: müşteri", output)

        rejected = self.write("tr.po", 'msgid "Email Address"\nmsgstr "Eposta adresi"\n')
        code, output = self.run_checker(rejected)
        self.assertEqual(code, 1, output)
        self.assertIn("uses the rejected form 'eposta'", output)

    def test_cc_p356_b_translated_brand_fails(self):
        csv_file = self.write("tr.csv", "Sign in with Keycloak,Anahtar Pelerini ile giriş yapın,\n")
        code, output = self.run_checker(csv_file)
        self.assertEqual(code, 1, output)
        self.assertIn("tr.csv:1: 'Keycloak' must not be translated", output)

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
        code, output = self.run_checker(po_file)
        self.assertEqual(code, 1, output)
        self.assertIn("tr.po:4: 'corecore' must not be translated", output)

    def test_product_name_from_brand_file_is_protected(self):
        brand_file = self.write("brand.env", "PRODUCT_NAME=Ornek Giris\nBRAND_DOMAIN=ornek.test\n")
        glossary = check_terminology.load_glossary(brand_file=brand_file)
        self.assertIn("Ornek Giris", glossary.protected)
        entry = check_terminology.Entry(brand_file, 1, "tr", "Open Ornek Giris.", "Örnek Girişi açın.")
        self.assertEqual(
            check_terminology.entry_problems(entry, glossary), ["'Ornek Giris' must not be translated"]
        )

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
        code, output = self.run_checker(csv_file)
        self.assertEqual(code, 0, output)

    def test_cc_p688_ubiquitous_language_checks_tr_en_gb_and_context_conflicts(self):
        en_gb_bad = self.write("en-GB.csv", "Organization,Organization,PLT Organization Membership\n")
        code, output = self.run_checker(en_gb_bad)
        self.assertEqual(code, 1, output)
        self.assertIn("uses the rejected form 'organization'", output)

        en_gb_ok = self.write("en-GB.csv", "Organization,Organisation,PLT Organization Membership\n")
        code, output = self.run_checker(en_gb_ok)
        self.assertEqual(code, 0, output)

        same_context_conflict = self.write("tr.csv", "Tenant Settings,Şirket Ayarları,PLT Tenant Settings\n")
        code, output = self.run_checker(same_context_conflict)
        self.assertEqual(code, 1, output)
        self.assertIn("conflicting", output)

        cross_context_ok = self.write(
            "tr.csv",
            """\
            Customer,Müşteri,crm
            Reseller Customer,Bayi Müşterisi,reseller
            You do not have permission to read this party account.,Bu cari hesabı okuma izniniz yok.,accounting
            Employee Name,Çalışan Adı,workforce
            Contact Person,İletişim Kişisi,person
            Organization Membership,Kuruluş Üyeliği,identity
            Company Ledger,Şirket Defteri,accounting
            Tenant Settings,Kiracı Ayarları,PLT Tenant Settings
            """,
        )
        code, output = self.run_checker(cross_context_ok)
        self.assertEqual(code, 0, output)


if __name__ == "__main__":
    unittest.main()
