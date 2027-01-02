"""G-64: the "AI Action Log" points at the real "Version" record. Checked without a site."""

import json
import sys
import unittest
from pathlib import Path

LOG_JSON = (
    Path(__file__).resolve().parents[2]
    / "apps/platform_core/platform_core/ai/doctype/plt_ai_action_log/plt_ai_action_log.json"
)
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

TR_CATALOG = ROOT / "apps/platform_core/platform_core/locale/tr.po"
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
        table = {(row[0], row[2]): row[1] for row in translation_catalog.read_rows(TR_CATALOG)}
        log_sources = {source for source, context in table if context == DOCTYPE}

        text = table.get((description, DOCTYPE), "")
        self.assertTrue(text.strip(), description)
        self.assertNotEqual(text, description)
        self.assertNotIn("Name of the Version document the write produced, if any.", log_sources)


if __name__ == "__main__":
    unittest.main()
