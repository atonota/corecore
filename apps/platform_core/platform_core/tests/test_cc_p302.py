# SPDX-License-Identifier: MIT
"""CC-P302: a language variant file keeps only the rows that differ from its root language.

Expected behaviour comes from task CC-P302 (GILT list of 26 December 2026, document 1, group 5):

- CC-P302-A: the `en-GB` file carries a row that is the same as in the root language. The check
  reports the row as redundant.
- CC-P302-B: a `tr-TR` user sees a text that is not in the variant file. The text comes from the
  `tr` file.

Each sample builds its own trial site (`cc-p302-*.test`) with its own synthetic app folder and
user. The check runs through `platform_core.translation_variants`, the same entry point the CI
step calls. The label sample runs through `session_locale.label_translator`, which the metadata
endpoint uses. The Frappe catalogue is stood in by the product file reader. That reader returns only
the rows of the exact file and does not merge the root language, so the root text must come from
the product fallback. All data is synthetic.
"""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from platform_core import translation_variants
from platform_core.tests.test_cc_159 import FakeMeta, LabelSandbox

ROOT = Path(__file__).resolve().parents[4]


def _trial_app(folder: Path, files: dict[str, str]) -> Path:
	"""Write one synthetic app with its translation files and return the app folder."""
	app = folder / "cc_p302_app"
	for relative_path, content in files.items():
		path = app / relative_path
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(content, encoding="utf-8")
	return app


class TestCCP302RedundantVariantRows(unittest.TestCase):
	def setUp(self):
		self.folder = Path(tempfile.mkdtemp(prefix="cc-p302-a."))
		self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))

	def test_cc_p302_a_en_gb_row_same_as_root_is_reported(self):
		app = _trial_app(
			self.folder,
			{
				"translations/en.csv": "Colour,Color,\nSave,Save,\n",
				"translations/en-GB.csv": "Colour,Color,\nOrganization,Organisation,\n",
			},
		)

		findings = translation_variants.redundant_variant_rows([app])

		self.assertEqual(
			[(finding.language, finding.root_language, finding.key) for finding in findings],
			[("en-GB", "en", "Colour")],
		)
		self.assertEqual(findings[0].path, app / "translations" / "en-GB.csv")

	def test_cc_p302_a_check_command_fails_on_the_redundant_row(self):
		app = _trial_app(
			self.folder,
			{
				"translations/en.csv": "Colour,Color,\n",
				"translations/en-GB.csv": "Colour,Color,\n",
			},
		)
		output = io.StringIO()

		with redirect_stdout(output):
			exit_code = translation_variants.main([str(app)])

		self.assertEqual(exit_code, 1)
		self.assertIn("en-GB.csv", output.getvalue())
		self.assertIn("Colour", output.getvalue())

	def test_source_language_root_without_a_file_is_the_source_text(self):
		# English is the source language. A row that repeats the source text adds nothing.
		app = _trial_app(self.folder, {"translations/en-GB.csv": "Save,Save,\nColor,Colour,\n"})

		findings = translation_variants.redundant_variant_rows([app])

		self.assertEqual([finding.key for finding in findings], ["Save"])

	def test_context_is_part_of_the_row_key(self):
		app = _trial_app(
			self.folder,
			{
				"translations/tr.csv": "Leave,İzin,HR\nLeave,Ayril,Button\n",
				"translations/tr-TR.csv": "Leave,İzin,HR\nLeave,Cik,Button\n",
			},
		)

		findings = translation_variants.redundant_variant_rows([app])

		self.assertEqual([finding.key for finding in findings], ["Leave:HR"])

	def test_po_variant_file_is_checked_against_its_root(self):
		app = _trial_app(
			self.folder,
			{
				"locale/tr.po": 'msgid ""\nmsgstr ""\n\nmsgid "Save"\nmsgstr "Kaydet"\n\n'
				'msgctxt "Form"\nmsgid "Leave"\nmsgstr "İzin"\n',
				"locale/tr_TR.po": 'msgid ""\nmsgstr ""\n\nmsgid "Save"\nmsgstr ""\n"Kay"\n"det"\n\n'
				'msgctxt "Form"\nmsgid "Leave"\nmsgstr "İzin günü"\n',
			},
		)

		findings = translation_variants.redundant_variant_rows([app])

		self.assertEqual([(finding.language, finding.key) for finding in findings], [("tr-TR", "Save")])

	def test_variant_with_only_different_rows_passes(self):
		app = _trial_app(
			self.folder,
			{
				"translations/tr.csv": "Save,Kaydet,\n",
				"translations/tr-TR.csv": "Leave,İzin günü,\n",
			},
		)
		output = io.StringIO()

		with redirect_stdout(output):
			exit_code = translation_variants.main([str(app)])

		self.assertEqual(exit_code, 0)
		self.assertEqual(translation_variants.redundant_variant_rows([app]), [])

	def test_repository_translation_files_keep_only_differences(self):
		apps = translation_variants.repository_apps(ROOT)

		self.assertIn("platform_core", {app.name for app in apps})
		self.assertEqual(translation_variants.redundant_variant_rows(apps), [])


class TestCCP302RootLanguageFallback(LabelSandbox):
	"""The labels come through `platform_core.api.meta.get_schema`, the product entry point."""

	def setUp(self):
		self.folder = Path(tempfile.mkdtemp(prefix="cc-p302-b."))
		self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
		app = _trial_app(
			self.folder,
			{
				"translations/tr.csv": "CC-P302 Save,Kaydet,\nCC-P302 Leave,İzin,\n",
				"translations/tr-TR.csv": "CC-P302 Leave,İzin günü,\n",
			},
		)
		self.files = translation_variants.TranslationFiles([app])

	def _labels(self, user_language: str) -> dict[str, str]:
		meta = FakeMeta(
			"CCP302 Variant Sample",
			[
				{"fieldname": "save_label", "fieldtype": "Data", "label": "CC-P302 Save"},
				{"fieldname": "leave_label", "fieldtype": "Data", "label": "CC-P302 Leave"},
			],
		)
		# Each catalogue holds only the rows of its exact file. The root is not merged in.
		catalogs = {language: self.files.exact_catalog(language) for language in ("tr-TR", "tr")}
		schema = self.call(
			meta,
			user="trial.b@cc-p302-b.test",
			user_language=user_language,
			company_language=None,
			catalogs=catalogs,
		)
		return self.labels(schema)

	def test_cc_p302_b_tr_tr_user_sees_root_text_missing_from_variant(self):
		labels = self._labels("tr-TR")

		self.assertEqual(labels["save_label"], "Kaydet")
		self.assertEqual(self.catalog_reads[:2], ["tr-TR", "tr"])

	def test_variant_row_wins_over_the_root_row(self):
		self.assertEqual(self._labels("tr-TR")["leave_label"], "İzin günü")

	def test_root_user_does_not_see_the_variant_row(self):
		self.assertEqual(self._labels("tr")["leave_label"], "İzin")

	def test_exact_variant_catalogue_does_not_hold_the_root_row(self):
		# The stand-in catalogue does not merge the root, so the fallback above is the product's.
		self.assertEqual(self.files.exact_catalog("tr-TR"), {"CC-P302 Leave": "İzin günü"})


if __name__ == "__main__":
	unittest.main()
