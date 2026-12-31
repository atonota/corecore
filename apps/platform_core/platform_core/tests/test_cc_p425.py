# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
"""CC-P425: server translations move from CSV files to PO files that Weblate reads.

A. The move keeps the row count and every text of each language.
B. A source text with two contexts keeps both translations.

Frappe reads a PO file after it compiles the file to MO. The Frappe tests run that real path
when Frappe 16 and Babel can be imported; without a bench they are skipped.
"""

import contextlib
import csv
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from platform_core import translation_catalog

REPOSITORY = Path(__file__).resolve().parents[4]
FRAPPE_APP_FOLDERS = sorted(
	path.parent for path in (REPOSITORY / "apps").glob("*/*/hooks.py") if path.parent.name != "tests"
)
SERVICE_FOLDERS = [REPOSITORY / "identity" / "identity_sync"]
CORE_CATALOG = REPOSITORY / "apps/platform_core/platform_core/locale/tr.po"
# Rows of a CSV file before the move. "Open" has two contexts and two translations.
LEGACY_ROWS = [
	["Open", "Aç", "button"],
	["Open", "Açık", "status"],
	["Plan {0} ends on {1}", '"{0}" planı {1} günü biter.', ""],
	["Line one\nline two", "Satır bir\nsatır iki", "PLT Help Topic"],
]
HAS_FRAPPE = all(importlib.util.find_spec(name) for name in ("frappe", "babel"))


def _csv_text(rows):
	buffer = io.StringIO()
	csv.writer(buffer, lineterminator="\n").writerows(rows)
	return buffer.getvalue()


def _legacy_app(folder: Path, files: dict[str, list[list[str]]]) -> Path:
	app = folder / "sample_app"
	(app / "translations").mkdir(parents=True)
	for language, rows in files.items():
		(app / "translations" / f"{language}.csv").write_text(_csv_text(rows), encoding="utf-8")
	return app


def _frappe_translations(app: Path, language: str, bench: Path) -> dict[str, str]:
	"""Compile the PO file the way `bench build` does and read it the way `frappe._` does."""
	from frappe import translate
	from frappe.gettext import translate as gettext

	with (
		mock.patch.object(gettext, "get_po_dir", lambda _app: app / "locale"),
		mock.patch.object(gettext, "get_locale_dir", lambda: bench / "assets" / "locale"),
		mock.patch.object(translate.frappe, "get_app_path", lambda *parts: str(app / parts[1])),
	):
		gettext._compile_translation("sample_app", language, force=True)
		return translate.get_translations_from_apps(language, apps=["sample_app"])


class CatalogMoveTest(unittest.TestCase):
	"""A: every language keeps its row count and texts after the move."""

	def test_move_keeps_rows_and_texts_of_every_language(self):
		with tempfile.TemporaryDirectory() as folder:
			app = _legacy_app(Path(folder), {"tr": LEGACY_ROWS, "de": LEGACY_ROWS[:1], "fi": []})

			with contextlib.redirect_stdout(io.StringIO()) as output:
				exit_code = translation_catalog.main(["migrate", str(app)])

			self.assertEqual(exit_code, 0)
			self.assertEqual(len(output.getvalue().splitlines()), 3)
			self.assertEqual(list((app / "translations").glob("*.csv")), [])
			self.assertEqual(translation_catalog.read_rows(app / "locale/tr.po"), LEGACY_ROWS)
			self.assertEqual(translation_catalog.read_rows(app / "locale/de.po"), LEGACY_ROWS[:1])
			self.assertEqual(translation_catalog.read_rows(app / "locale/fi.po"), [])
			self.assertIn('"Language: tr\\n"', (app / "locale/tr.po").read_text(encoding="utf-8"))

	def test_move_never_overwrites_an_existing_catalog(self):
		with tempfile.TemporaryDirectory() as folder:
			app = _legacy_app(Path(folder), {"tr": LEGACY_ROWS})
			translation_catalog.write_rows(app / "locale/tr.po", [["Close", "Kapat", ""]], "tr")

			with self.assertRaises(FileExistsError):
				translation_catalog.migrate(app)

			self.assertTrue((app / "translations/tr.csv").exists())
			self.assertEqual(translation_catalog.read_rows(app / "locale/tr.po"), [["Close", "Kapat", ""]])

	def test_repository_keeps_server_translations_only_in_po_files(self):
		for folder in [*FRAPPE_APP_FOLDERS, *SERVICE_FOLDERS]:
			with self.subTest(folder=folder.relative_to(REPOSITORY)):
				self.assertEqual(list((folder / "translations").glob("*.csv")), [])
				for path in translation_catalog.catalog_paths(folder):
					rows = translation_catalog.read_rows(path)
					keys = [(source, context) for source, _text, context in rows]
					self.assertEqual(len(keys), len(set(keys)), path)
					self.assertEqual(translation_catalog.parse_rows(path.read_text(encoding="utf-8")), rows)
		self.assertGreater(len(translation_catalog.read_rows(CORE_CATALOG)), 2000)

	@unittest.skipUnless(HAS_FRAPPE, "Frappe 16 and Babel are not installed.")
	def test_frappe_reads_the_moved_catalog_like_the_csv_file(self):
		with tempfile.TemporaryDirectory() as folder:
			app = _legacy_app(Path(folder), {"tr": LEGACY_ROWS})
			from frappe import translate

			with mock.patch.object(translate.frappe, "get_app_path", lambda *parts: str(app / parts[1])):
				from_csv = translate.get_translations_from_csv("tr", "sample_app")
			translation_catalog.migrate(app)

			self.assertEqual(_frappe_translations(app, "tr", Path(folder) / "bench"), from_csv)


class CatalogContextTest(unittest.TestCase):
	"""B: one source text with two contexts keeps both translations."""

	def test_two_contexts_of_one_source_stay_two_entries(self):
		text = translation_catalog.format_rows(LEGACY_ROWS[:2], "tr")

		self.assertEqual(text.count('msgid "Open"'), 2)
		self.assertIn('msgctxt "button"\nmsgid "Open"\nmsgstr "Aç"', text)
		self.assertIn('msgctxt "status"\nmsgid "Open"\nmsgstr "Açık"', text)
		self.assertEqual(translation_catalog.parse_rows(text), LEGACY_ROWS[:2])

	def test_repository_catalog_keeps_both_translations_of_enabled(self):
		rows = translation_catalog.read_rows(CORE_CATALOG)

		self.assertIn(["Enabled", "Açık", "PLT AI API"], rows)
		self.assertIn(["Enabled", "Etkin", "PLT Event Subscription"], rows)

	def test_a_repeated_source_and_context_is_refused(self):
		with self.assertRaises(ValueError):
			translation_catalog.format_rows([LEGACY_ROWS[0], LEGACY_ROWS[0]], "tr")

	@unittest.skipUnless(HAS_FRAPPE, "Frappe 16 and Babel are not installed.")
	def test_frappe_keys_both_contexts(self):
		with tempfile.TemporaryDirectory() as folder:
			app = _legacy_app(Path(folder), {"tr": LEGACY_ROWS[:2]})
			translation_catalog.migrate(app)

			translations = _frappe_translations(app, "tr", Path(folder) / "bench")

		self.assertEqual(translations["Open:button"], "Aç")
		self.assertEqual(translations["Open:status"], "Açık")


if __name__ == "__main__":
	unittest.main()
