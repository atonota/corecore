# SPDX-License-Identifier: MIT
"""CC-P298: a tr.csv catalog moves to XLIFF 2.1 and back through dev/translation_xliff.py.

The tests run the tool as a command, the way a translator or a maintainer calls it.
"""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "dev/translation_xliff.py"
CATALOGS = sorted(
    path
    for path in ROOT.glob("**/translations/tr.csv")
    if ".git" not in path.parts and "node_modules" not in path.parts
)
NS = {"x": "urn:oasis:names:tc:xliff:document:2.0", "slr": "urn:oasis:names:tc:xliff:sizerestriction:2.0"}


def run_tool(*arguments):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(TOOL), *map(str, arguments)],
        capture_output=True,
        text=True,
        check=False,
    )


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
                root = ET.parse(xliff).getroot()
                self.assertEqual(root.get("version"), "2.1")
                expected = read_rows(catalog)
                units = root.findall(".//x:unit", NS)
                self.assertEqual(len(units), len(expected))
                for unit, (_source, _translation, context) in zip(units, expected):
                    notes = [n.text or "" for n in unit.findall("x:notes/x:note[@category='context']", NS)]
                    self.assertEqual(notes, [context] if context else [])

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
        unit = ET.parse(xliff).getroot().find(".//x:unit[@name='Save']", NS)
        self.assertEqual(unit.get(f"{{{NS['slr']}}}sizeRestriction"), "10")
        self.assertEqual(unit.find("x:notes/x:note[@category='translator']", NS).text, "Button label.")
        self.assertEqual(unit.find("x:notes/x:note[@category='context']", NS).text, "Form")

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

        result = run_tool("import", xliff, catalog)

        self.assertEqual(result.returncode, 1)
        self.assertIn('"Save" (Form)', result.stderr)
        self.assertIn("22 characters, the limit is 10", result.stderr)
        self.assertNotIn("Close", result.stderr)
        self.assertEqual(catalog.read_bytes(), before)

    def test_b_import_honours_size_restriction_in_xliff(self):
        catalog = self.write_catalog([["Close", "Kapat", ""]])
        xliff = self.work / "tr.xlf"
        self.assertEqual(run_tool("export", catalog, xliff).returncode, 0)
        text = xliff.read_text(encoding="utf-8").replace(
            'name="Close"', 'name="Close" slr:sizeRestriction="3"'
        )
        xliff.write_text(text, encoding="utf-8")
        result = run_tool("import", xliff, catalog)
        self.assertEqual(result.returncode, 1)
        self.assertIn('"Close"', result.stderr)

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

        result = run_tool("import", xliff, catalog)

        self.assertEqual(result.returncode, 1)
        self.assertIn("DOCTYPE", result.stderr)
        self.assertNotIn("SECRET-CONTENT-298", result.stderr + result.stdout)
        self.assertEqual(catalog.read_bytes(), before)

    def test_c_import_refuses_entity_declaration_without_doctype_keyword_case(self):
        catalog = self.write_catalog([["Close", "Kapat", ""]])
        xliff = self.work / "evil.xlf"
        xliff.write_text('<?xml version="1.0"?><!doctype x [<!entity a "b">]><x/>', encoding="utf-8")
        result = run_tool("import", xliff, catalog)
        self.assertEqual(result.returncode, 1)
        self.assertIn("DOCTYPE", result.stderr)

    def test_side_files_in_repository_are_valid(self):
        sidecars = [catalog for catalog in CATALOGS if catalog.with_name("tr.notes.json").exists()]
        self.assertTrue(sidecars)
        for catalog in sidecars:
            with self.subTest(catalog=catalog.relative_to(ROOT).as_posix()):
                result = run_tool("check", catalog)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_check_reports_stale_side_file_entry(self):
        catalog = self.write_catalog([["Close", "Kapat", ""]], [{"source": "Gone", "note": "Old row."}])
        result = run_tool("check", catalog)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Gone", result.stderr)


if __name__ == "__main__":
    unittest.main()
