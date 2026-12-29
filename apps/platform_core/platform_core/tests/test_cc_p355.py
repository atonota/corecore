# SPDX-License-Identifier: MIT
"""CC-P355: machine drafts of the server translations wait for human review.

Expected behaviour comes from task CC-P355:

- CC-P355-A: a draft file is read. Every row carries the review mark.
- CC-P355-B: one row loses a placeholder. The check fails.

The tests call `platform_core.translation_drafts`, the module the check command and the CI gate use.
Each case writes its own source catalog and draft file in a temporary folder. The machine
translator is a local stand-in; the product passes the real one in.
The last class runs the same check on the committed draft files of both apps.
"""

import csv
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from platform_core import translation_drafts

APPS = Path(__file__).resolve().parents[3]
SOURCE_ROWS = [
	["Account Name", "Hesap", ""],
	["Invoice {0} is due on {1}.", "{0} fatura, son gün {1}.", "press_tr"],
	["Open <b>{title}</b> now.", "<b>{title}</b> kayit.", "platform_core"],
	["Accept the privacy notice to continue.", "Aydinlatma metni.", "press_tr"],
]
GERMAN = {
	"Account Name": "Kontoname",
	"Invoice {0} is due on {1}.": "Rechnung {0} ist am {1} fällig.",
	"Open <b>{title}</b> now.": "Öffnen Sie <b>{title}</b> jetzt.",
}


def write_csv(path, rows):
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("w", encoding="utf-8", newline="") as handle:
		csv.writer(handle, lineterminator="\n").writerows(rows)


def german_translator(source, context):
	return GERMAN[source]


class DraftFileIsMarkedForReview(unittest.TestCase):
	"""CC-P355-A"""

	def test_every_row_of_a_draft_file_waits_for_review(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)

			written = translation_drafts.write_draft(app, "de", german_translator)
			rows = translation_drafts.read_draft(written)

			self.assertEqual(written, app / "translations" / "drafts" / "de.csv")
			self.assertEqual([row.source for row in rows], list(GERMAN))
			self.assertTrue(rows)
			for row in rows:
				self.assertEqual(row.review, translation_drafts.REVIEW_PENDING, row.source)
			self.assertEqual(translation_drafts.check_draft(app, "de"), [])

	def test_legal_text_is_not_machine_translated(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)
			asked = []

			def translator(source, context):
				asked.append(source)
				return GERMAN[source]

			translation_drafts.write_draft(app, "de", translator)

			self.assertNotIn("Accept the privacy notice to continue.", asked)

	def test_a_row_without_the_review_mark_fails_the_check(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)
			write_csv(app / "translations" / "drafts" / "de.csv", [["Account Name", "Kontoname", ""]])

			problems = translation_drafts.check_draft(app, "de")

			self.assertEqual(len(problems), 1)
			self.assertIn("review", problems[0])


class MissingPlaceholderFailsTheCheck(unittest.TestCase):
	"""CC-P355-B"""

	def test_a_draft_row_without_a_placeholder_fails_the_check(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)
			pending = translation_drafts.REVIEW_PENDING
			write_csv(
				app / "translations" / "drafts" / "de.csv",
				[
					["Account Name", "Kontoname", "", pending],
					["Invoice {0} is due on {1}.", "Rechnung {0} ist fällig.", "press_tr", pending],
				],
			)

			problems = translation_drafts.check_draft(app, "de")

			self.assertEqual(len(problems), 1)
			self.assertIn("{1}", problems[0])
			with redirect_stdout(io.StringIO()) as output:
				exit_code = translation_drafts.main(["check", str(app)])
			self.assertNotEqual(exit_code, 0)
			self.assertIn("{1}", output.getvalue())

	def test_a_changed_tag_fails_the_check(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)
			write_csv(
				app / "translations" / "drafts" / "de.csv",
				[
					[
						"Open <b>{title}</b> now.",
						"Öffnen Sie <i>{title}</i> jetzt.",
						"platform_core",
						"needs_review",
					]
				],
			)

			problems = translation_drafts.check_draft(app, "de")

			self.assertEqual(len(problems), 1)
			self.assertIn("<b>", problems[0])

	def test_the_writer_refuses_a_translation_that_drops_a_placeholder(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)
			broken = dict(GERMAN, **{"Invoice {0} is due on {1}.": "Rechnung ist fällig."})

			with self.assertRaises(translation_drafts.DraftError):
				translation_drafts.write_draft(app, "de", lambda source, context: broken[source])

			self.assertFalse((app / "translations" / "drafts" / "de.csv").exists())

	def test_a_missing_draft_language_fails_the_check(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)

			problems = translation_drafts.check_app(app)

			self.assertEqual(len(problems), len(translation_drafts.DRAFT_LANGUAGES))


class DraftTranslators(unittest.TestCase):
	"""The translators that fill a draft keep the source placeholders."""

	def test_english_drafts_follow_the_regional_spelling(self):
		source = "Pick a color for {0} in the catalog, then open `color_code`."
		british = translation_drafts.english_translator("en-GB")(source, "")
		american = translation_drafts.english_translator("en-US")("The organisation was cancelled.", "")

		self.assertEqual(british, "Pick a colour for {0} in the catalogue, then open `color_code`.")
		self.assertEqual(american, "The organization was canceled.")

	def test_swiss_german_draft_comes_from_the_german_draft(self):
		with tempfile.TemporaryDirectory() as folder:
			app = Path(folder) / "sample_app" / "sample_app"
			write_csv(app / "translations" / "tr.csv", [["Size", "Boyut", ""]])
			translation_drafts.write_draft(app, "de", lambda source, context: "Größe")

			translation_drafts.write_draft(app, "de-CH", translation_drafts.translator_for(app, "de-CH"))

			self.assertEqual(
				translation_drafts.read_draft(app / "translations" / "drafts" / "de-CH.csv")[0].translation,
				"Grösse",
			)

	def test_gateway_translator_sends_catalog_text_to_the_route(self):
		calls = []

		def complete(route, messages):
			calls.append((route, messages))
			return {"text": " Rechnung {0} \n"}

		translator = translation_drafts.GatewayTranslator("translation", "de", complete=complete)

		self.assertEqual(translator("Invoice {0}", "press_tr"), "Rechnung {0}")
		route, messages = calls[0]
		self.assertEqual(route, "translation")
		self.assertIn("de", messages[0]["content"])
		self.assertEqual(messages[1]["content"], "Invoice {0}\nContext: press_tr")


class CommittedDrafts(unittest.TestCase):
	"""The committed drafts of both apps cover the 15 languages and pass the same check."""

	def test_the_task_languages_are_the_draft_languages(self):
		self.assertEqual(
			set(translation_drafts.DRAFT_LANGUAGES),
			{
				"ru",
				"en-GB",
				"en-US",
				"en-CA",
				"fr-CA",
				"de-CH",
				"fr-CH",
				"it-CH",
				"sv",
				"nb",
				"fi",
				"fr",
				"de",
				"es",
				"en-AU",
			},
		)

	def test_committed_drafts_pass_the_check(self):
		for app in (APPS / "platform_core" / "platform_core", APPS / "press_tr" / "press_tr"):
			with self.subTest(app=app.name):
				self.assertEqual(translation_drafts.check_app(app), [])
