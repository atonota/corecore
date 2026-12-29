# SPDX-License-Identifier: MIT
"""Self tests for the SDK message source language check (CC-P418)."""

import tempfile
import unittest
from pathlib import Path

from sdk_source_language import MESSAGE, RULE, SDK_DIR, sdk_source_language_checks

REPO_ROOT = Path(__file__).resolve().parents[2]


def _scan(root):
    findings = []
    status = sdk_source_language_checks(root, lambda path, line, rule, message: findings.append(
        (path.relative_to(root).as_posix(), line, rule, message)
    ))
    return status, findings


class SdkSourceLanguageTest(unittest.TestCase):
    def write(self, root, name, text):
        path = root / SDK_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_turkish_messages_fail_with_their_lines(self):
        with tempfile.TemporaryDirectory() as temp_root:
            root = Path(temp_root)
            self.write(
                root,
                "sample.py",
                "import frappe\n"
                "def check(value):\n"
                "    if not value:\n"
                "        raise ValueError(\"Geçersiz değer\")\n"
                "    frappe.throw(frappe._(f\"Kayıt {value} bulunamadı\"))\n",
            )
            status, findings = _scan(root)
        where = f"{SDK_DIR.as_posix()}/sample.py"
        self.assertEqual(status, "fail")
        self.assertEqual(findings, [(where, 4, RULE, MESSAGE), (where, 5, RULE, MESSAGE)])

    def test_english_messages_locale_data_and_tests_pass(self):
        with tempfile.TemporaryDirectory() as temp_root:
            root = Path(temp_root)
            self.write(
                root,
                "sample.py",
                "MONTHS = (\"Ocak\", \"Şubat\")\n"
                "def check(value):\n"
                "    if value not in MONTHS:\n"
                "        raise ValueError(sdk_message(\"Invalid month.\"))\n",
            )
            self.write(root, "test_sample.py", "raise ValueError(\"Geçersiz\")\n")
            self.assertEqual(_scan(root), ("pass", []))

    def test_repository_sdk_has_no_turkish_message_source(self):
        self.assertEqual(_scan(REPO_ROOT), ("pass", []))


if __name__ == "__main__":
    unittest.main()
