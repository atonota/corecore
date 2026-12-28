# SPDX-License-Identifier: MIT
"""AI-01: the gate reports AI coverage by field, function and class as numerator and denominator."""

import io
import json
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gate

APP = "apps/coverage_app/coverage_app"
DOCTYPE = f"{APP}/records/doctype/sample_card/sample_card.json"
SOURCE_MARKER = "SENTINEL-SOURCE-TEXT-7f3a"


class AiCoverageTests(unittest.TestCase):
    def setUp(self):
        # The fixture lives outside any repository, so Git based checks see no tracked files.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.write(f"{APP}/__init__.py", "")
        self.write(f"{APP}/hooks.py", 'app_name = "coverage_app"\n')

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")

    def write_doctype(self, fields):
        document = {
            "doctype": "DocType",
            "name": "Sample Card",
            "description": f"Card. {SOURCE_MARKER}",
            "fields": fields,
        }
        self.write(DOCTYPE, json.dumps(document, indent=1))

    def coverage(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ["ai-readiness", "--root", str(self.root), "--json"]
        with patch("sys.argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            code = gate.main()
        self.assertIn(code, (0, 1), stderr.getvalue())
        self.assertNotIn(SOURCE_MARKER, stdout.getvalue() + stderr.getvalue())
        return json.loads(stdout.getvalue())["coverage"]

    def test_counts_covered_units_over_all_units_per_kind(self):
        self.write_doctype(
            [
                {"fieldtype": "Section Break", "fieldname": "section"},
                {"fieldtype": "Data", "fieldname": "title", "description": f"Title. {SOURCE_MARKER}"},
                {"fieldtype": "Int", "fieldname": "count", "description": "Count."},
                {"fieldtype": "Data", "fieldname": "note"},
            ]
        )
        self.write(
            f"{APP}/cards.py",
            f'''
            class Documented:
                """Hold a card. {SOURCE_MARKER}"""

                def read(self):
                    """Read the card."""

                def write(self):
                    pass

                def _private(self):
                    pass


            class Bare:
                pass


            def public_documented():
                """Return a card."""


            def public_bare():
                pass


            def _helper():
                pass
            ''',
        )
        self.write(
            f"{APP}/tests/test_cards.py",
            """
            class Helper:
                pass


            def test_nothing():
                pass
            """,
        )

        coverage = self.coverage()

        self.assertEqual(
            coverage["field"], {"covered": 2, "total": 3, "skipped": 0, "status": "measured"}
        )
        self.assertEqual(
            coverage["class"], {"covered": 1, "total": 2, "skipped": 0, "status": "measured"}
        )
        self.assertEqual(
            coverage["function"], {"covered": 2, "total": 4, "skipped": 0, "status": "measured"}
        )

    def test_skipped_analysis_does_not_count_as_coverage(self):
        self.write(DOCTYPE, "{ not json")
        self.write(f"{APP}/broken.py", "def broken(:\n")
        self.write(f"{APP}/fine.py", 'def ready():\n    """Ready."""\n')

        coverage = self.coverage()

        self.assertEqual(
            coverage["field"], {"covered": 0, "total": 0, "skipped": 1, "status": "not_run"}
        )
        self.assertEqual(
            coverage["function"], {"covered": 1, "total": 1, "skipped": 1, "status": "partial"}
        )
        self.assertEqual(
            coverage["class"], {"covered": 0, "total": 0, "skipped": 1, "status": "not_run"}
        )


if __name__ == "__main__":
    unittest.main()
