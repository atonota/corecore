# SPDX-License-Identifier: MIT
"""AI-02: the AI readiness gate checks the semantic description of every field.

Expected behaviour comes from task CC-P477 (AI-02):

- A: a custom field without a description is reported with its file and field name.
- B: a child table field without a description is reported with its file and field name.

The tests call the gate's command line entry point on an isolated sample app in a temporary
folder. No production data and no network are used.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

READINESS = Path(__file__).resolve().parents[4] / "dev/ai_readiness"
if str(READINESS) not in sys.path:
	sys.path.insert(0, str(READINESS))

import gate

APP = "apps/ai_02_app/ai_02_app"
CUSTOM = f"{APP}/ai_02_module/custom/sample_card.json"
FIXTURE = f"{APP}/fixtures/custom_field.json"
CHILD = f"{APP}/ai_02_module/doctype/sample_card_line/sample_card_line.json"


def custom_field(dt, fieldname, fieldtype="Data", description=None):
	record = {"doctype": "Custom Field", "dt": dt, "fieldname": fieldname, "fieldtype": fieldtype}
	if description is not None:
		record["description"] = description
	return record


class FieldSemanticsTests(unittest.TestCase):
	def setUp(self):
		temporary = tempfile.TemporaryDirectory()
		self.addCleanup(temporary.cleanup)
		self.root = Path(temporary.name).resolve()
		self.write(f"{APP}/__init__.py", "")
		self.write(f"{APP}/hooks.py", 'app_name = "ai_02_app"\n')

	def write(self, path, content):
		file = self.root / path
		file.parent.mkdir(parents=True, exist_ok=True)
		file.write_text(
			content if isinstance(content, str) else json.dumps(content, indent=1), encoding="utf-8"
		)

	def run_gate(self):
		stdout, stderr = io.StringIO(), io.StringIO()
		argv = ["ai-readiness", "--root", str(self.root), "--json"]
		with patch("sys.argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
			code = gate.main()
		self.assertIn(code, (0, 1), stderr.getvalue())
		report = json.loads(stdout.getvalue())
		findings = [finding for finding in report["findings"] if finding["rule"] == "doctype"]
		messages = {(finding["path"], finding["message"]) for finding in findings}
		return messages, report["coverage"]["field"]

	def test_custom_field_without_description_is_reported_with_file_and_field(self):
		self.write(
			CUSTOM,
			{
				"doctype": "Sample Card",
				"custom_fields": [
					custom_field("Sample Card", "custom_score"),
					custom_field("Sample Card", "custom_note", description="  "),
					custom_field("Sample Card", "custom_owner", description="Owner of the card."),
					custom_field("Sample Card", "custom_section", fieldtype="Section Break"),
				],
			},
		)
		self.write(FIXTURE, [custom_field("Sample Card", "custom_region"), {"doctype": "Role", "name": "X"}])

		messages, coverage = self.run_gate()

		self.assertEqual(
			messages,
			{
				(CUSTOM, "Custom field 'custom_score' on 'Sample Card' needs a description."),
				(CUSTOM, "Custom field 'custom_note' on 'Sample Card' needs a description."),
				(FIXTURE, "Custom field 'custom_region' on 'Sample Card' needs a description."),
			},
		)
		self.assertEqual((coverage["covered"], coverage["total"]), (1, 4))

	def test_child_table_field_without_description_is_reported_with_file_and_field(self):
		self.write(
			CHILD,
			{
				"doctype": "DocType",
				"name": "Sample Card Line",
				"istable": 1,
				"description": "One line of a sample card.",
				"fields": [
					{"fieldtype": "Data", "fieldname": "item", "description": "Item on the line."},
					{"fieldtype": "Currency", "fieldname": "amount"},
				],
			},
		)
		self.write(
			CUSTOM,
			{
				"doctype": "Sample Card",
				"custom_fields": [
					custom_field("Sample Card", "custom_lines", fieldtype="Table", description="Card lines."),
					custom_field("Sample Card Line", "custom_tax", fieldtype="Percent"),
				],
			},
		)

		messages, coverage = self.run_gate()

		self.assertEqual(
			messages,
			{
				(CHILD, "Field 'amount' needs a description."),
				(CUSTOM, "Custom field 'custom_tax' on 'Sample Card Line' needs a description."),
			},
		)
		self.assertEqual((coverage["covered"], coverage["total"]), (2, 4))


if __name__ == "__main__":
	unittest.main()
