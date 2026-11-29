"""G-64: the "AI Action Log" points at the real "Version" record. Checked without a site."""

import csv
import json
import unittest
from pathlib import Path

LOG_JSON = (
    Path(__file__).resolve().parents[2]
    / "apps/platform_core/platform_core/ai/doctype/plt_ai_action_log/plt_ai_action_log.json"
)
TR_CSV = Path(__file__).resolve().parents[2] / "apps/platform_core/platform_core/translations/tr.csv"
DOCTYPE = "PLT AI Action Log"


class ActionLogVersionLinkTests(unittest.TestCase):
    def test_version_field_links_to_the_version_doctype(self):
        fields = {field["fieldname"]: field for field in json.loads(LOG_JSON.read_text())["fields"]}

        self.assertEqual(fields["version"]["fieldtype"], "Link")
        self.assertEqual(fields["version"]["options"], "Version")
        self.assertTrue(fields["version"].get("read_only"))

    def test_version_description_is_translated_with_the_doctype_as_context(self):
        fields = {field["fieldname"]: field for field in json.loads(LOG_JSON.read_text())["fields"]}
        description = fields["version"]["description"]
        with TR_CSV.open(encoding="utf-8", newline="") as handle:
            table = {(row[0], row[2]): row[1] for row in csv.reader(handle) if len(row) == 3}
        log_sources = {source for source, context in table if context == DOCTYPE}

        text = table.get((description, DOCTYPE), "")
        self.assertTrue(text.strip(), description)
        self.assertNotEqual(text, description)
        self.assertNotIn("Name of the Version document the write produced, if any.", log_sources)


if __name__ == "__main__":
    unittest.main()
