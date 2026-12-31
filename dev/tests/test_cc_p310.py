# SPDX-License-Identifier: MIT
"""CC-P310: CI checks placeholders, tags, numbers and injections in every translation catalog.

The `dev-tests` CI job runs this file with `unittest discover -s dev/tests`.
The last test runs the check on the real catalogs, so a broken row fails CI.
"""

import contextlib
import importlib.util
import io
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace

DEV = Path(__file__).resolve().parents[1]
SCRIPT = DEV / "check_translation_catalogs.py"
SPEC = importlib.util.spec_from_file_location("check_translation_catalogs", SCRIPT)
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)

LONG_SOURCE = "Choose the company before you open the report."


class CatalogCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
        return path

    def run_check(self, *paths: Path) -> SimpleNamespace:
        """Call the entry point of the command with the arguments that CI and developers pass."""
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            returncode = CHECKER.main([str(path) for path in paths])
        return SimpleNamespace(returncode=returncode, stdout=stdout.getvalue(), stderr=stderr.getvalue())

    def errors(self, path: Path) -> list[str]:
        return [finding.message for finding in CHECKER.check_files([path]) if finding.error]

    def warnings(self, path: Path) -> list[str]:
        return [finding.message for finding in CHECKER.check_files([path]) if not finding.error]


class TestAcceptance(CatalogCase):
    def test_a_dropped_positional_placeholder_fails_with_file_and_line(self):
        path = self.write(
            "app/app/translations/tr.csv",
            """
            Company,Şirket,
            Record {0} is closed.,Kayıt kapandı.,
            """,
        )

        check_run = self.run_check(path)

        self.assertEqual(check_run.returncode, 1, check_run.stdout + check_run.stderr)
        self.assertIn(f"{path}:2: error: placeholders differ", check_run.stderr)
        self.assertIn("source has {0}, translation has none", check_run.stderr)

    def test_b_template_expression_in_translation_fails_as_injection(self):
        path = self.write(
            "app/app/translations/tr.csv",
            "Welcome,Hoş geldiniz {{ frappe.session }},\n",
        )

        check_run = self.run_check(path)

        self.assertEqual(check_run.returncode, 1, check_run.stdout + check_run.stderr)
        self.assertIn(f"{path}:1: error: template injection", check_run.stderr)

    def test_c_long_untranslated_row_warns_but_passes(self):
        path = self.write("app/app/translations/tr.csv", f"{LONG_SOURCE},{LONG_SOURCE},\n")

        check_run = self.run_check(path)

        self.assertEqual(check_run.returncode, 0, check_run.stdout + check_run.stderr)
        self.assertIn(f"{path}:1: warning: translation is the same as the long source", check_run.stdout)
        self.assertEqual(check_run.stderr, "")

    def test_short_identical_row_is_not_reported(self):
        path = self.write("app/app/translations/tr.csv", "PDF,PDF,\nAPI,API,\n")

        self.assertEqual(CHECKER.check_files([path]), [])


class TestRules(CatalogCase):
    def test_named_placeholder_must_match(self):
        path = self.write(
            "app/app/translations/tr.csv",
            "Hello {name},Merhaba {ad},\nHello {name},Merhaba {name},\n",
        )

        findings = CHECKER.check_files([path])

        self.assertEqual([(finding.line, finding.error) for finding in findings], [(1, True)])
        self.assertIn("source has {name}, translation has {ad}", findings[0].message)

    def test_reordered_placeholders_and_percent_sign_are_accepted(self):
        path = self.write(
            "app/app/translations/tr.csv",
            "VAT {0}%,KDV %{0},\nMove {0} to {1},{1} yerine {0} taşıyın,\n",
        )

        self.assertEqual(CHECKER.check_files([path]), [])

    def test_html_tags_must_match(self):
        path = self.write(
            "app/app/translations/tr.csv",
            """
            Use <b>Save</b>,<b>Kaydet</b> düğmesini kullanın,
            Use <b>Save</b>,Kaydet düğmesini kullanın,
            "For example, `users/<user>`.","Örneğin `users/<kullanıcı>`.",
            """,
        )

        findings = CHECKER.check_files([path])

        self.assertEqual([finding.line for finding in findings], [2])
        self.assertIn("HTML tags differ", findings[0].message)

    def test_lost_number_fails_and_added_number_warns(self):
        path = self.write(
            "app/app/translations/tr.csv",
            """
            Wait 300 seconds.,30 saniye bekleyin.,
            Wait five seconds.,5 saniye bekleyin.,
            """,
        )

        findings = CHECKER.check_files([path])

        self.assertEqual(
            [(finding.line, finding.error, finding.message) for finding in findings],
            [
                (1, True, "numbers differ: translation lacks 300"),
                (1, False, "numbers differ: translation adds 30"),
                (2, False, "numbers differ: translation adds 5"),
            ],
        )

    def test_script_and_javascript_link_fail(self):
        path = self.write(
            "app/app/translations/tr.csv",
            """
            Open,<script>alert(1)</script>Aç,
            Link,"<a href=""javascript:alert(1)"">Bağlantı</a>",
            Save,{% if x %}Kaydet{% endif %},
            """,
        )

        injections = [message for message in self.errors(path) if message.startswith("template injection")]

        self.assertEqual(
            injections,
            [
                "template injection: translation carries a script tag",
                "template injection: translation carries a javascript: link",
                "template injection: translation carries a template statement {%",
            ],
        )

    def test_po_entries_report_the_msgid_line(self):
        path = self.write(
            "app/app/locale/tr.po",
            """
            msgid ""
            msgstr ""
            "Language: tr\\n"

            #: app/api.py:10
            msgctxt "app"
            msgid "Record {0} "
            "is closed."
            msgstr "Kayıt kapandı."

            msgid "One {count} file"
            msgid_plural "{count} files"
            msgstr[0] "{count} dosya"
            msgstr[1] "{count} dosyalar {{ x }}"

            msgid "Untranslated {0}"
            msgstr ""
            """,
        )

        findings = CHECKER.check_files([path])

        self.assertEqual(
            [(finding.line, finding.message.split(":")[0]) for finding in findings],
            [(6, "placeholders differ"), (11, "template injection")],
        )

    def test_unreadable_po_fails(self):
        path = self.write("app/app/locale/tr.po", 'msgid "A"\nunknown "B"\n')

        self.assertEqual(len(self.errors(path)), 1)
        self.assertEqual(self.run_check(path).returncode, 1)

    def test_catalog_files_finds_csv_and_po_and_skips_dependencies(self):
        expected = [
            self.write("apps/one/one/locale/de.po", ""),
            self.write("apps/one/one/translations/tr.csv", ""),
            self.write("identity/sync/translations/tr.csv", ""),
        ]
        self.write("apps/one/node_modules/x/translations/tr.csv", "")
        self.write("apps/one/one/translations/notes.txt", "")

        self.assertEqual(CHECKER.catalog_files(self.root), sorted(expected))


class TestRepositoryCatalogs(unittest.TestCase):
    def test_every_repository_catalog_passes(self):
        paths = CHECKER.catalog_files()
        names = {CHECKER.relative_name(path) for path in paths}

        self.assertTrue(
            {
                "apps/platform_core/platform_core/locale/tr.po",
                "apps/press_tr/press_tr/locale/tr.po",
                "identity/identity_sync/locale/tr.po",
                "apps/tr_localization/tr_localization/locale/tr.po",
            }
            <= names,
            names,
        )
        errors = [finding.render() for finding in CHECKER.check_files(paths) if finding.error]
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
