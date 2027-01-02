"""G-73 menu translation moved from frappesetup PR 55 to the repository root (AJA-1673).

The Frappe test in platform_core needs a bench. This test reads the same PO entry with the
standard library only:

    python3 -I -m unittest discover -s deploy/tests
"""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHELL = ROOT / "apps/platform_core/platform_core/shell"
CATALOG_PATH = ROOT / "apps/platform_core/platform_core/locale/tr.po"
sys.path.insert(0, str(ROOT / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402
READINESS = ROOT / "dev/ai_readiness"
FRAPPE_TYPO = "Bağlı Uyulamalar"


def readiness_translations():
    sys.path.insert(0, str(READINESS))
    try:
        import translations
    finally:
        sys.path.remove(str(READINESS))
    return translations


class MenuTranslationLayoutTests(unittest.TestCase):
    def test_frappe_test_sits_at_the_root(self):
        self.assertTrue((SHELL / "test_sidebar_translations.py").is_file())
        self.assertFalse((ROOT / "backend").exists())

    def test_connected_app_row_has_the_fix_and_no_context(self):
        rows = [row for row in translation_catalog.read_rows(CATALOG_PATH) if row[0] == "Connected App"]
        self.assertEqual(len(rows), 1, rows)
        _source, translation, *context = rows[0]
        self.assertEqual(translation, "Bağlı Uygulamalar")
        self.assertFalse(any(context), context)

    def test_wrong_connected_app_translation_conflicts_with_core(self):
        translations = readiness_translations()
        findings = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tr.csv"
            path.write_text("Connected App,Yanlış,\n", encoding="utf-8")
            translations.check_csv(path, {"Connected App": FRAPPE_TYPO}, lambda *args: findings.append(args))
        self.assertEqual([(line, rule) for _, line, rule, _ in findings], [(1, "translation-core")])

    def test_readiness_gate_accepts_only_this_typo_fix(self):
        translations = readiness_translations()
        self.assertEqual(
            translations.CORE_CORRECTIONS, {("tr", "Connected App"): (FRAPPE_TYPO, "Bağlı Uygulamalar")}
        )
        findings = []

        def emit(_path, line, rule, _message):
            findings.append((line, rule))

        translations.check_csv(CATALOG_PATH, {"Connected App": FRAPPE_TYPO}, emit)
        self.assertEqual(findings, [])
        translations.check_csv(CATALOG_PATH, {"Connected App": "Bağlantılı Uygulama"}, emit)
        self.assertEqual([rule for _line, rule in findings], ["translation-core"])


if __name__ == "__main__":
    unittest.main()
