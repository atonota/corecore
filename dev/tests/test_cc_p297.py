# SPDX-License-Identifier: MIT
"""CC-P297: the tr.po catalogs follow the termbase in contracts/termbase.json.

The tests call dev/check_translations.py the same way its command line does.
Each case writes its own catalog and termbase, so the repository files do not change the result.
The last tests run the check on the real catalogs and the real termbase.
"""

import contextlib
import csv
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DEV = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_translations", DEV / "check_translations.py")
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


def write_catalog(path, rows):
    """Write CSV-style row lines as the PO catalog the check reads (CC-P425)."""
    path.write_text(CHECKER.translation_catalog.format_rows(csv.reader(rows), "tr"), encoding="utf-8")

TERMBASE = {
    "version": 1,
    "source_language": "en-GB",
    "target_language": "tr",
    "terms": [{"source": "password", "target": "parola", "forbidden": ["şifre", "şifrenizi"]}],
    "do_not_translate": ["OAuth", "MCP"],
    "pending": [],
}


class TermbaseCheckTest(unittest.TestCase):
    def run_check(self, rows, termbase=TERMBASE):
        """Write a catalog and a termbase, run the check and return its exit code and output."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            catalog = folder / "tr.po"
            write_catalog(catalog, rows)
            termbase_path = folder / "termbase.json"
            termbase_path.write_text(json.dumps(termbase), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = CHECKER.check_termbase([catalog], termbase_path)
            return code, output.getvalue()

    def test_cc_p297_a_forbidden_translation_fails_with_row_and_term(self):
        code, output = self.run_check(
            [
                "Saved,Kaydedildi,",
                "Change your password.,Şifrenizi değiştirin.,",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("tr.po:11:", output)
        self.assertIn('"Change your password."', output)
        self.assertIn('"şifrenizi"', output)
        self.assertIn('use "parola"', output)

    def test_cc_p297_b_translated_name_fails(self):
        code, output = self.run_check(["Sign in with OAuth.,Açık Yetkilendirme ile giriş yapın.,"])
        self.assertEqual(code, 1)
        self.assertIn("tr.po:8:", output)
        self.assertIn('"OAuth" must stay untranslated', output)

    def test_cc_p297_c_rows_that_follow_the_termbase_pass(self):
        code, output = self.run_check(
            [
                "Change your password.,Parolanızı değiştirin.,",
                "Sign in with OAuth.,OAuth ile giriş yapın.,",
                '"MCP calls, per day",Günlük MCP çağrısı,',
                "Encryption key,Şifreleme anahtarı,",
                "Open Password Reset.,“Şifre Sıfırlama” ekranını açın.,",
            ]
        )
        self.assertEqual((code, output), (0, ""))

    def test_pending_row_is_skipped_and_a_stale_entry_fails(self):
        termbase = dict(TERMBASE)
        termbase["pending"] = [
            {"file": "tr.po", "source": "Change your password.", "rule": "password"},
            {"file": "tr.po", "source": "Gone row.", "rule": "MCP"},
        ]
        rows = ["Change your password.,Şifrenizi değiştirin.,"]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            catalog = folder / "tr.po"
            write_catalog(catalog, rows)
            termbase_path = folder / "termbase.json"
            termbase_path.write_text(json.dumps(termbase), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = CHECKER.check_termbase([catalog], termbase_path, root=folder)
        self.assertEqual(code, 1)
        self.assertNotIn("şifrenizi", output.getvalue())
        self.assertIn("pending entry is stale, remove it: Gone row. (MCP)", output.getvalue())

    def test_repository_catalogs_follow_the_termbase(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = CHECKER.check_termbase()
        self.assertEqual((code, output.getvalue()), (0, ""))

    def test_repository_termbase_lists_untranslated_names(self):
        termbase = json.loads((CHECKER.ROOT / "contracts/termbase.json").read_text(encoding="utf-8"))
        self.assertIn("OAuth", termbase["do_not_translate"])
        self.assertIn("MCP", termbase["do_not_translate"])
        for term in termbase["terms"]:
            self.assertTrue(term["source"] and term["target"] and term["forbidden"], term)

    def test_command_line_fails_when_the_termbase_check_fails(self):
        with mock.patch.object(CHECKER, "check_termbase", return_value=1) as check:
            self.assertEqual(CHECKER.main(), 1)
        check.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
