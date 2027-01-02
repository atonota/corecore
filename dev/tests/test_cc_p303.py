# SPDX-License-Identifier: MIT
"""CC-P303: the translation check finds catalog rows whose text left the code."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

DEV = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_translations", DEV / "check_translations.py")
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)

DOCTYPE = {
    "doctype": "DocType",
    "name": "PLT Example Rule",
    "description": "Rules that an example module keeps.",
    "fields": [
        {"fieldname": "state", "fieldtype": "Select", "label": "State", "options": "Open\nClosed"},
        {
            "fieldname": "note",
            "fieldtype": "Data",
            "label": "Note",
            "description": "Short note for the rule.",
        },
    ],
}


class ExampleRepository:
    """Build a small apps/ and contracts/ tree like the real repository."""

    def __init__(self, directory: str):
        self.root = Path(directory)
        self.app = self.root / "apps" / "example_app" / "example_app"
        (self.app / "translations").mkdir(parents=True)
        (self.app / "rules" / "doctype" / "plt_example_rule").mkdir(parents=True)
        (self.root / "contracts").mkdir()
        (self.root / "contracts" / "locales.json").write_text(
            json.dumps({"open_languages": ["en", "tr"]}), encoding="utf-8"
        )
        (self.app / "rules" / "doctype" / "plt_example_rule" / "plt_example_rule.json").write_text(
            json.dumps(DOCTYPE), encoding="utf-8"
        )

    def write_code(self, source: str):
        (self.app / "service.py").write_text(source, encoding="utf-8")

    def write_catalog(self, *rows: str):
        (self.app / "translations" / "tr.csv").write_text(
            "".join(row + "\n" for row in rows), encoding="utf-8"
        )

    def run(self) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = CHECKER.main(self.root)
        return code, output.getvalue()


DOCTYPE_ROWS = (
    "PLT Example Rule,Örnek Kural,",
    "Rules that an example module keeps.,Örnek modülün tuttuğu kurallar.,",
    "State,Durum,PLT Example Rule",
    "Open,Açık,PLT Example Rule",
    "Closed,Kapalı,PLT Example Rule",
    "Note,Not,PLT Example Rule",
    "Short note for the rule.,Kural için kısa not.,PLT Example Rule",
)


class TestCcP303(unittest.TestCase):
    def test_a_catalog_row_without_source_in_code_fails_with_its_text(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = ExampleRepository(directory)
            repository.write_code('from frappe import _\n\ndef save():\n\treturn _("Rule saved.")\n')
            repository.write_catalog(
                *DOCTYPE_ROWS, "Rule saved.,Kural kaydedildi.,", "Rule removed.,Kural silindi.,"
            )
            code, output = repository.run()
        self.assertEqual(code, 1)
        self.assertIn(
            "apps/example_app/example_app/translations/tr.csv:9: orphan translation row: Rule removed.",
            output,
        )
        self.assertNotIn("Rule saved.", output)

    def test_b_plain_log_error_title_fails_with_its_line_number(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = ExampleRepository(directory)
            repository.write_code(
                "import frappe\n\ndef fail():\n"
                '\tfrappe.log_error(title="Delivery failed", message="raw trace")\n'
                '\tfrappe.log_error("Sync failed")\n'
                '\tfrappe.log_error(title=frappe._("Rule saved."), message="raw trace")\n'
            )
            repository.write_catalog(*DOCTYPE_ROWS, "Rule saved.,Kural kaydedildi.,")
            code, output = repository.run()
        self.assertEqual(code, 1)
        self.assertIn("apps/example_app/example_app/service.py:4: user message must use _()", output)
        self.assertIn("apps/example_app/example_app/service.py:5: user message must use _()", output)
        self.assertNotIn("service.py:6", output)

    def test_c_matching_catalog_passes_and_prints_coverage_per_open_language(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = ExampleRepository(directory)
            repository.write_code(
                "import frappe\nfrom frappe import _\n\nPENDING = ' Ask an approver.'\n\n"
                "def save():\n"
                '\tfrappe.log_error(title=_("Rule saved."), message="raw trace")\n'
                '\treturn _("Rule needs a name.")\n\n'
                'TOOLS = [{"description": "Propose a rule." + PENDING}]\n'
            )
            repository.write_catalog(
                *DOCTYPE_ROWS,
                "Rule saved.,Kural kaydedildi.,",
                "Propose a rule. Ask an approver.,Kural öner.,",
            )
            code, output = repository.run()
        self.assertEqual(code, 0, output)
        self.assertIn("Translation coverage en: 100.0% (9 of 9 source texts)", output)
        self.assertIn("Translation coverage tr: 88.9% (8 of 9 source texts)", output)
        self.assertNotIn("orphan", output)

    def test_webhook_review_title_is_english_and_translated(self):
        webhooks = CHECKER.ROOT / "apps/platform_core/platform_core/sdk/webhooks.py"
        catalog = CHECKER.ROOT / "apps/platform_core/platform_core/translations/tr.csv"
        self.assertEqual(CHECKER.violations(webhooks), [])
        translated, _texts = CHECKER.python_texts(webhooks)
        self.assertIn("Review the webhook delivery", translated)
        rows = {row[0]: row[1] for _line, row in CHECKER.csv_rows(catalog)}
        self.assertEqual(rows["Review the webhook delivery"], "Bildirim teslimini inceleyin")

    def test_repository_catalogs_have_no_orphan_rows(self):
        source_texts = CHECKER.code_texts(CHECKER.ROOT)
        found = [
            (CHECKER.relative_name(path, CHECKER.ROOT), line, text)
            for path in CHECKER.catalog_files(CHECKER.ROOT)
            for line, text in CHECKER.orphan_rows(path, source_texts)
        ]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
