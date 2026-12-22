# SPDX-License-Identifier: MIT
"""AJA-1316: DocType files keep the format of a Frappe export.

Frappe 16 writes a DocType file with `frappe.as_json(doc) + "\\n"` (frappe/modules/export_file.py:64).
`frappe.as_json` sorts the keys, indents by one space, uses ", " / ": " separators and writes
non-ASCII characters as `\\u` escapes (frappe/__init__.py:1447-1461). A hand-edited file in another
format makes the next `bench export` rewrite the whole file, and the real change hides in the diff.
These checks read the source only, so GitHub CI runs them without a Frappe bench.
"""

import json
import unittest
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
APPS = ROOT / "apps"
PLATFORM = "apps/platform_core/platform_core/"
PRESS = "apps/press_tr/press_tr/"

# The compliance report of 27 November 2026 found these eight files in another format.
REPORT_FILES = (
    PLATFORM + "identity/doctype/plt_enterprise_idp_domain/plt_enterprise_idp_domain.json",
    PLATFORM + "identity/doctype/plt_enterprise_idp_exception/plt_enterprise_idp_exception.json",
    PLATFORM + "model_gateway/doctype/plt_ai_file_chunk/plt_ai_file_chunk.json",
    PLATFORM + "model_gateway/doctype/plt_ai_file_job/plt_ai_file_job.json",
    PLATFORM + "model_gateway/doctype/plt_ai_usage_log/plt_ai_usage_log.json",
    PRESS + "press_identity/doctype/ptr_identity_link/ptr_identity_link.json",
    PRESS + "press_identity/doctype/ptr_keycloak_session/ptr_keycloak_session.json",
    PRESS + "press_identity/doctype/ptr_recovery_review/ptr_recovery_review.json",
)

# Files added after the report in another format. They are outside AJA-1316 and wait for their own
# job. Remove a path from this list when its file is exported again. Do not add new paths.
LATER_FILES = frozenset(
    {
        PLATFORM + "idempotency/doctype/plt_bulk_job/plt_bulk_job.json",
        PLATFORM + "idempotency/doctype/plt_bulk_job_row/plt_bulk_job_row.json",
        PLATFORM + "identity/doctype/plt_terms_acceptance/plt_terms_acceptance.json",
        PLATFORM + "identity/doctype/plt_terms_version/plt_terms_version.json",
        PLATFORM + "shell/doctype/plt_saved_list_view/plt_saved_list_view.json",
        PRESS + "press_billing/doctype/ptr_exchange_rate/ptr_exchange_rate.json",
        PRESS + "press_billing/doctype/ptr_iyzico_payment_record/ptr_iyzico_payment_record.json",
        PRESS + "press_billing/doctype/ptr_iyzico_webhook_log/ptr_iyzico_webhook_log.json",
        "apps/tr_localization/tr_localization/turkey_localization/doctype/trl_district/trl_district.json",
    }
)


def export_text(definition) -> str:
    """The text Frappe 16 writes for `definition`."""
    return json.dumps(definition, indent=1, sort_keys=True, separators=(",", ": "), ensure_ascii=True) + "\n"


def doctype_files():
    """Every DocType definition file under apps/: `<folder>/doctype/<name>/<name>.json`."""
    for path in sorted(APPS.glob("*/**/doctype/*/*.json")):
        if path.stem != path.parent.name:
            continue
        definition = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(definition, dict) and definition.get("doctype") == "DocType":
            yield path, definition


def format_problem(path: Path, definition) -> Optional[str]:
    text = path.read_text(encoding="utf-8")
    if text == export_text(definition):
        return None
    return f"{path.relative_to(ROOT)}: not in the Frappe export format"


class ExportTextTests(unittest.TestCase):
    def test_export_text_matches_frappe(self):
        field = {"label": "Şube", "fieldname": "branch"}
        definition = {"name": "PLT Example", "doctype": "DocType", "fields": [field]}
        self.assertEqual(
            export_text(definition),
            '{\n "doctype": "DocType",\n "fields": [\n  {\n   "fieldname": "branch",\n'
            '   "label": "\\u015eube"\n  }\n ],\n "name": "PLT Example"\n}\n',
        )

    def test_a_hand_edited_file_is_found(self):
        path = ROOT / "dev/tests/test_doctype_export_format.py"
        self.assertIsNotNone(format_problem(path, {"doctype": "DocType"}))


class DoctypeExportFormatTests(unittest.TestCase):
    def test_report_files_are_in_the_export_format(self):
        problems = []
        for relative in REPORT_FILES:
            path = ROOT / relative
            self.assertTrue(path.is_file(), relative)
            problem = format_problem(path, json.loads(path.read_text(encoding="utf-8")))
            if problem:
                problems.append(problem)
        self.assertEqual(problems, [])

    def test_every_other_doctype_file_is_in_the_export_format(self):
        files = list(doctype_files())
        self.assertGreater(len(files), 40)
        problems = [
            problem
            for path, definition in files
            if str(path.relative_to(ROOT)) not in LATER_FILES
            and (problem := format_problem(path, definition))
        ]
        self.assertEqual(problems, [])

    def test_the_report_files_are_not_waived(self):
        self.assertFalse(set(REPORT_FILES) & LATER_FILES)


if __name__ == "__main__":
    unittest.main()
