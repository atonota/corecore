# SPDX-License-Identifier: MIT
"""CC-P298: a tr.csv catalog moves to XLIFF 2.1 and back through dev/translation_xliff.py.

The tests call the command line entry point, the way a translator or a maintainer runs the tool.
"""

import contextlib
import csv
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "dev/translation_xliff.py"
CATALOGS = sorted(
    path
    for path in ROOT.glob("**/translations/tr.csv")
    if ".git" not in path.parts and "node_modules" not in path.parts
)
SLR = "urn:oasis:names:tc:xliff:sizerestriction:2.0"
SPEC = importlib.util.spec_from_file_location("translation_xliff", TOOL)
XLIFF = importlib.util.module_from_spec(SPEC)
sys.modules.setdefault(SPEC.name, XLIFF)
SPEC.loader.exec_module(XLIFF)


class Outcome:
    def __init__(self, returncode, stdout, stderr):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def run_tool(*arguments):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        returncode = XLIFF.main([str(argument) for argument in arguments])
    return Outcome(returncode, stdout.getvalue(), stderr.getvalue())


def units(xliff):
    document = XLIFF.parse_xliff(xliff.read_bytes())
    return document, document.units


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return [(row + [""])[:3] for row in csv.reader(handle) if row]


class TestCcP298(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.work = Path(self.directory.name)

    def write_catalog(self, rows, entries=None):
        catalog = self.work / "translations" / "tr.csv"
        catalog.parent.mkdir(exist_ok=True)
        with catalog.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle, lineterminator="\n").writerows(rows)
        if entries is not None:
            catalog.with_name("tr.notes.json").write_text(
                json.dumps({"version": 1, "entries": entries}), encoding="utf-8"
            )
        return catalog

    def test_a_round_trip_keeps_rows_and_contexts(self):
        """CC-P298-A: every repository catalog survives export and import unchanged."""
        self.assertGreaterEqual(len(CATALOGS), 4)
        for catalog in CATALOGS:
            with self.subTest(catalog=catalog.relative_to(ROOT).as_posix()):
                copy = self.work / catalog.relative_to(ROOT)
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(catalog.read_bytes())
                sidecar = catalog.with_name("tr.notes.json")
                if sidecar.exists():
                    copy.with_name("tr.notes.json").write_bytes(sidecar.read_bytes())
                xliff = copy.with_suffix(".xlf")

                exported = run_tool("export", copy, xliff)
                self.assertEqual(exported.returncode, 0, exported.stderr)
                document, exported_units = units(xliff)
                self.assertEqual(document.attributes.get("version"), "2.1")
                expected = read_rows(catalog)
                self.assertEqual(len(exported_units), len(expected))
                for unit, (source, translation, context) in zip(exported_units, expected):
                    notes = [note for category, note in unit.notes if category == "context"]
                    self.assertEqual(notes, [context] if context else [])
                    self.assertEqual(unit.segments, [{"source": source, "target": translation}])

                copy.write_text("", encoding="utf-8")
                imported = run_tool("import", xliff, copy)
                self.assertEqual(imported.returncode, 0, imported.stderr)
                self.assertEqual(read_rows(copy), expected)

    def test_a_side_file_adds_translator_note_and_limit(self):
        catalog = self.write_catalog(
            [["Save", "Kaydet", "Form"], ["Close", "Kapat", ""]],
            [{"source": "Save", "context": "Form", "note": "Button label.", "max_length": 10}],
        )
        xliff = self.work / "tr.xlf"
        self.assertEqual(run_tool("export", catalog, xliff).returncode, 0)
        text = xliff.read_text(encoding="utf-8")
        self.assertIn('<unit id="u1" name="Save" slr:sizeRestriction="10">', text)
        self.assertIn('<note category="translator">Button label.</note>', text)
        unit = units(xliff)[1][0]
        self.assertEqual(unit.attributes[f"{SLR} sizeRestriction"], "10")
        self.assertEqual(unit.notes, [("context", "Form"), ("translator", "Button label.")])

    def test_b_import_refuses_translation_over_limit_by_row_name(self):
        """CC-P298-B: a translation longer than its limit stops the import and names the row."""
        catalog = self.write_catalog(
            [["Save", "Kaydet", "Form"], ["Close", "Kapat", ""]],
            [{"source": "Save", "context": "Form", "max_length": 10}],
        )
        xliff = self.work / "tr.xlf"
        self.assertEqual(run_tool("export", catalog, xliff).returncode, 0)
        before = catalog.read_bytes()
        # The translator removes the size attribute too: the side file still holds the limit.
        text = xliff.read_text(encoding="utf-8").replace(
            "<target>Kaydet</target>", "<target>Kaydı tamamla ve sakla</target>"
        )
        text = text.replace(' slr:sizeRestriction="10"', "")
        xliff.write_text(text, encoding="utf-8")

        outcome = run_tool("import", xliff, catalog)

        self.assertEqual(outcome.returncode, 1)
        self.assertIn('"Save" (Form)', outcome.stderr)
        self.assertIn("22 characters, the limit is 10", outcome.stderr)
        self.assertNotIn("Close", outcome.stderr)
        self.assertEqual(catalog.read_bytes(), before)

    def test_b_import_honours_size_restriction_in_xliff(self):
        catalog = self.write_catalog([["Close", "Kapat", ""]])
        xliff = self.work / "tr.xlf"
        self.assertEqual(run_tool("export", catalog, xliff).returncode, 0)
        text = xliff.read_text(encoding="utf-8").replace(
            'name="Close"', 'name="Close" slr:sizeRestriction="3"'
        )
        xliff.write_text(text, encoding="utf-8")
        outcome = run_tool("import", xliff, catalog)
        self.assertEqual(outcome.returncode, 1)
        self.assertIn('"Close"', outcome.stderr)

    def test_c_import_refuses_external_entity_without_reading_it(self):
        """CC-P298-C: an XLIFF file with an external entity is refused before the entity is read."""
        catalog = self.write_catalog([["Close", "Kapat", ""]])
        before = catalog.read_bytes()
        secret = self.work / "secret.txt"
        secret.write_text("SECRET-CONTENT-298", encoding="utf-8")
        xliff = self.work / "evil.xlf"
        xliff.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<!DOCTYPE xliff [<!ENTITY leak SYSTEM "{secret.as_uri()}">]>\n'
            '<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.1" srcLang="en" trgLang="tr">'
            '<file id="f1"><unit id="u1" name="Close"><segment><source>Close</source>'
            "<target>&leak;</target></segment></unit></file></xliff>\n",
            encoding="utf-8",
        )

        outcome = run_tool("import", xliff, catalog)

        self.assertEqual(outcome.returncode, 1)
        self.assertIn("DOCTYPE", outcome.stderr)
        self.assertNotIn("SECRET-CONTENT-298", outcome.stderr + outcome.stdout)
        self.assertEqual(catalog.read_bytes(), before)

    def test_c_import_refuses_entity_declaration_without_doctype_keyword_case(self):
        catalog = self.write_catalog([["Close", "Kapat", ""]])
        xliff = self.work / "evil.xlf"
        xliff.write_text('<?xml version="1.0"?><!doctype x [<!entity a "b">]><x/>', encoding="utf-8")
        outcome = run_tool("import", xliff, catalog)
        self.assertEqual(outcome.returncode, 1)
        self.assertIn("DOCTYPE", outcome.stderr)

    def test_side_files_in_repository_are_valid(self):
        sidecars = [catalog for catalog in CATALOGS if catalog.with_name("tr.notes.json").exists()]
        self.assertTrue(sidecars)
        for catalog in sidecars:
            with self.subTest(catalog=catalog.relative_to(ROOT).as_posix()):
                outcome = run_tool("check", catalog)
                self.assertEqual(outcome.returncode, 0, outcome.stderr)

    def test_check_reports_stale_side_file_entry(self):
        catalog = self.write_catalog([["Close", "Kapat", ""]], [{"source": "Gone", "note": "Old row."}])
        outcome = run_tool("check", catalog)
        self.assertEqual(outcome.returncode, 1)
        self.assertIn("Gone", outcome.stderr)


if __name__ == "__main__":
    unittest.main()
