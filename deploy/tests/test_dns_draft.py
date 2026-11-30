"""The DNS draft for corecore.dev and idpass.dev (AJA-4475, parent AJA-4455).

These tests run with the standard library only:

    python3 -I -m unittest discover -s deploy/tests
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DRAFT = ROOT / "docs" / "dagitim" / "dns-taslagi.md"
UNKNOWN = "DevOps sorumlusu belirler"
HEADER = ["Tür", "Ad", "Değer", "Ortam", "Not"]


def cells(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def record_rows(text):
    """Return the body rows of every record table, found by its five-column header."""
    rows, in_table = [], False
    for line in text.splitlines():
        if not line.startswith("|"):
            in_table = False
            continue
        row = cells(line)
        if row == HEADER:
            in_table = True
            continue
        if in_table and not set("".join(row)) <= set("-: "):
            rows.append(row)
    return rows


class DnsDraftTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(DRAFT.is_file(), f"{DRAFT} is missing")
        self.text = DRAFT.read_text(encoding="utf-8")
        self.rows = record_rows(self.text)

    def test_every_record_has_type_name_and_value(self):
        self.assertTrue(self.rows, "no record table with Tür, Ad, Değer, Ortam, Not")
        for row in self.rows:
            self.assertEqual(len(row), len(HEADER), row)
            kind, name, target = row[:3]
            self.assertTrue(kind and name and target, row)

    def test_no_api_login_spelling(self):
        self.assertNotIn("api.login.", self.text)

    def test_identity_hosts_are_listed(self):
        names = {row[1].strip("`") for row in self.rows}
        self.assertIn("login.idpass.dev", names)
        self.assertIn("api.idpass.dev", names)

    def test_unknown_values_are_left_to_the_devops_owner(self):
        targets = [row[2] for row in self.rows]
        self.assertIn(UNKNOWN, targets)
        for target in targets:
            # No invented IP address may stand in a value cell.
            self.assertIsNone(re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", target), target)
            self.assertIsNone(re.search(r"\b[0-9a-f]{1,4}(:[0-9a-f]{0,4}){2,7}\b", target, re.I), target)

    def test_no_secret_material(self):
        for pattern in (r"-----BEGIN", r"(?i)password\s*=", r"(?i)token\s*=", r"(?i)api[_-]?key\s*=", r"ghp_", r"sk-"):
            self.assertIsNone(re.search(pattern, self.text), pattern)

    def test_steps_come_first(self):
        self.assertIn("DevOps sorumlusu taslağı kesinleştirir", self.text)
        self.assertIn("Alan adı sorumlusu GoDaddy", self.text)
        self.assertLess(self.text.index("Alan adı sorumlusu"), self.text.index("| Tür |"))


if __name__ == "__main__":
    unittest.main()
