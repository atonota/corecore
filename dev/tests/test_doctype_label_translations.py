# SPDX-License-Identifier: MIT
"""AJA-1316: the field labels that the compliance report found without Turkish text.

The desk translates a field label with the DocType name as context
(frappe/public/js/frappe/form/controls/base_input.js). So every label below needs a row in
`platform_core/locale/tr.po` with the label, a Turkish text and the DocType name.
The list is the report's count of 27 November 2026, found again with the same rule: a field label,
not a Section Break, without any row in the catalog of its app.
These checks read the source only, so GitHub CI runs them without a Frappe bench.
"""

import json
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "apps/platform_core/platform_core"
CATALOG = PACKAGE / "locale/tr.po"
sys.path.insert(0, str(ROOT / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

REPORT_LABELS = {
    "PLT AI API": ("OAuth Client ID", "Weight"),
    "PLT AI Account": ("Provider",),
    "PLT AI File Chunk": ("Byte Count",),
    "PLT AI Model": ("Provider",),
    "PLT AI Provider": ("Provider Name",),
    "PLT AI Usage Log": ("Provider",),
    "PLT Enterprise IdP Domain": ("Domain", "Verification Method", "Verification Record", "Verified On"),
    "PLT Enterprise IdP Exception": (
        "Allowed Domains",
        "Approval Principal",
        "Expires On",
        "Kind",
        "Organization",
        "Provider Alias",
        "Provider Document",
        "Reason",
        "Supersedes",
    ),
    "PLT Idempotency Key": (
        "Attempt ID",
        "Endpoint",
        "Finished At",
        "Idempotency Key",
        "Lock Expires At",
        "Organization",
        "Request Digest",
        "Response Status",
        "Result Document Type",
        "Result Name",
    ),
    "PLT MCP Call Budget": ("Calls",),
    "PLT Verification Case": ("Case ID", "Decided Attempt", "Latest Attempt", "Outcome"),
    "PLT Verification Notice": ("Attempt", "Case ID", "Event ID", "Outcome"),
}


def catalog_rows():
    return translation_catalog.read_rows(CATALOG)


def doctype_labels():
    """DocType name -> field labels of the platform_core DocType files."""
    labels = {}
    for path in PACKAGE.glob("**/doctype/*/*.json"):
        if path.stem != path.parent.name:
            continue
        definition = json.loads(path.read_text(encoding="utf-8"))
        if definition.get("doctype") == "DocType":
            labels[definition["name"]] = {field.get("label") for field in definition.get("fields", [])}
    return labels


class ReportLabelTranslationTests(unittest.TestCase):
    def test_the_report_counted_39_labels(self):
        self.assertEqual(sum(len(labels) for labels in REPORT_LABELS.values()), 39)

    def test_every_report_label_is_still_a_field_label(self):
        labels = doctype_labels()
        missing = sorted(
            f"{doctype}: {label}"
            for doctype, expected in REPORT_LABELS.items()
            for label in expected
            if label not in labels.get(doctype, set())
        )
        self.assertEqual(missing, [])

    def test_every_report_label_has_a_turkish_row_with_the_doctype_context(self):
        rows = {(row[0], row[2] if len(row) > 2 else ""): row[1] for row in catalog_rows()}
        missing = sorted(
            f"{doctype}: {label}"
            for doctype, expected in REPORT_LABELS.items()
            for label in expected
            if not rows.get((label, doctype), "").strip()
        )
        self.assertEqual(missing, [])

    def test_the_new_rows_are_not_repeated(self):
        wanted = {(label, doctype) for doctype, expected in REPORT_LABELS.items() for label in expected}
        counts = Counter((row[0], row[2] if len(row) > 2 else "") for row in catalog_rows())
        repeated = sorted(f"{context}: {source}" for source, context in wanted if counts[source, context] > 1)
        self.assertEqual(repeated, [])

    def test_the_turkish_text_differs_from_the_english_label(self):
        same = sorted(
            f"{row[2]}: {row[0]}"
            for row in catalog_rows()
            if len(row) > 2 and row[0] in REPORT_LABELS.get(row[2], ()) and row[1] == row[0]
        )
        self.assertEqual(same, [])


if __name__ == "__main__":
    unittest.main()
