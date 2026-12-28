# SPDX-License-Identifier: MIT
"""Every document type of this app has a Turkish name that the menu can find.

Frappe translates sidebar labels without a context. A row that only has a context is not used there,
and the menu then shows the English source name.
"""

import csv
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestDoctypeMenuNames(unittest.TestCase):
	def test_every_doctype_name_has_a_row_without_a_context(self):
		with (ROOT / "translations" / "tr.csv").open(encoding="utf-8", newline="") as handle:
			names = [row[0] for row in csv.reader(handle) if len(row) > 1 and row[1] and not any(row[2:])]
		doctypes = {
			definition["name"]
			for path in ROOT.glob("**/doctype/*/*.json")
			if isinstance(definition := json.loads(path.read_text(encoding="utf-8")), dict)
			and definition.get("doctype") == "DocType"
		}
		self.assertGreater(len(doctypes), 50)
		self.assertEqual(sorted(doctypes - set(names)), [])
		self.assertEqual([name for name in sorted(doctypes) if names.count(name) > 1], [])


if __name__ == "__main__":
	unittest.main()
