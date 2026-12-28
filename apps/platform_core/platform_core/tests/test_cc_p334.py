# SPDX-License-Identifier: MIT
"""CC-P334: the open languages and the regional formats of the target markets.

The product owner keeps only English and Turkish open (27 December 2026). The formats of the
other locales and the draft catalogues stay in the app.

The tests call the product entry points: `session_locale.get_locale` (the locale of the
bootstrap) and `platform_core.api.meta.get_schema` (labels through `label_translator`). Only the
Frappe services are test doubles, as in the CC-P268 tests, so no site is needed. Each example
builds its own user and catalogues. Expected values come from the task and from CLDR, not from
the table under test.
"""

import ast
import csv
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests import test_cc_p268 as harness

PACKAGE = Path(__file__).resolve().parents[1]
APPS = PACKAGE.parents[1]
ROOT = APPS.parent
CONTRACT = ROOT / "contracts" / "locales.json"
TABLE_COPY = PACKAGE / "config" / "locale_formats.json"
TURKEY_SETUP = PACKAGE / "config" / "turkey_setup.py"

session_locale = harness.session_locale
locale_chain = harness.locale_chain


def _load_market_languages():
	if harness.REAL_FRAPPE:
		return importlib.import_module("platform_core.config.market_languages")
	with patch.dict(sys.modules, harness._stand_ins()):
		return importlib.import_module("platform_core.config.market_languages")


market_languages = _load_market_languages()
HOOKS = PACKAGE / "hooks.py"

# The task's list of market locales. tr-TR stays.
MARKET_LOCALES = (
	"tr-TR", "ru-RU", "en-GB", "en-US", "en-CA", "fr-CA", "de-CH", "fr-CH", "it-CH",
	"sv-SE", "nb-NO", "fi-FI", "fr-FR", "de-DE", "es-ES", "en-AU",
)  # fmt: skip
# Drafts of closed languages. The files stay in the app.
DRAFT_LANGUAGES = ("ru", "fr", "de", "it", "sv", "nb", "fi", "es")
OPEN_LOCALES = ("tr-TR", "en-GB", "en-US", "en-CA", "en-AU")
FORMAT_FIELDS = {
	"locale",
	"date_format",
	"time_format",
	"hour_cycle",
	"number_format",
	"currency",
	"first_day_of_the_week",
	"paper_size",
}
# Each app keeps its translations in its own catalogue type.
TRANSLATION_FILES = {
	"platform_core": "platform_core/translations/{language}.csv",
	"press_tr": "press_tr/translations/{language}.csv",
	"tr_localization": "tr_localization/locale/{language}.po",
}


class TestCCP334(harness.LocaleSandbox):
	def test_a_user_with_a_closed_language_sees_the_company_language(self):
		"""The user picked French before it closed. The screen follows the company, without an error."""
		for closed in ("fr", "de-CH", "ru-RU", "it_CH", "pl"):
			with self.subTest(language=closed):
				locale = self.locale(
					user="ccp334-a@example.test", user_language=closed, tenant_language="tr-TR"
				)
				self.assertEqual(locale["language_tag"], "tr-TR")
				self.assertEqual(locale["fallback_chain"], ["tr-TR", "tr", "en-GB"])

	def test_closed_languages_everywhere_give_english(self):
		locale = self.locale(
			user="ccp334-d@example.test",
			user_language="fr-FR",
			department_language="de-DE",
			tenant_language="es-ES",
			system_language="ru",
			form={"_lang": "sv-SE"},
		)

		self.assertEqual(locale["language_tag"], "en-GB")
		# The texts are English. The dates and numbers of the user stay French.
		self.assertEqual(locale["formats"]["locale"], "fr-FR")

	def test_a_closed_language_shows_no_text_of_its_catalogue(self):
		"""The draft catalogue stays in the app. A label never comes from it."""
		meta = harness.FakeMeta(
			"CCP334 Closed Sample",
			[{"fieldname": "ccp334_amount", "fieldtype": "Data", "label": "CCP334 Amount"}],
		)
		catalogs = {"de": {"CCP334 Amount": "CCP334 Betrag"}, "tr": {"CCP334 Amount": "CCP334 Tutar"}}
		labels = self.labels(
			meta, catalogs, user="ccp334-e@example.test", user_language="de-CH", tenant_language="tr-TR"
		)

		self.assertEqual(labels, {"ccp334_amount": "CCP334 Tutar"})
		self.assertNotIn("de", self.catalog_reads)

	def test_cc_p334_b_en_us_week_starts_on_sunday_on_letter_paper(self):
		"""CC-P334-B: the user picks en-US. The week starts on Sunday and the paper is Letter."""
		locale = self.locale(user="ccp334-b@example.test", user_language="en-US", tenant_language="tr-TR")

		self.assertEqual(locale["language_tag"], "en-US")
		formats = locale["formats"]
		self.assertEqual(formats["locale"], "en-US")
		self.assertEqual(formats["first_day_of_the_week"], "Sunday")
		self.assertEqual(formats["paper_size"], "Letter")
		self.assertEqual(formats["date_format"], "mm/dd/yyyy")
		self.assertEqual(formats["hour_cycle"], "h12")
		self.assertEqual(formats["currency"], "USD")


class TestMarketLocales(harness.LocaleSandbox):
	def test_every_market_locale_has_its_own_formats(self):
		for tag in MARKET_LOCALES:
			with self.subTest(tag=tag):
				formats = session_locale.regional_formats(tag)
				self.assertEqual(set(formats), FORMAT_FIELDS)
				self.assertEqual(formats["locale"], tag)

	def test_only_english_and_turkish_locales_can_be_picked(self):
		for tag in MARKET_LOCALES:
			with self.subTest(tag=tag):
				locale = self.locale(user=f"ccp334-{tag.lower()}@example.test", form={"_lang": tag})
				expected = tag if tag in OPEN_LOCALES else "en-GB"
				self.assertEqual(locale["language_tag"], expected)

	def test_letter_only_in_the_united_states_and_canada(self):
		for tag in MARKET_LOCALES:
			with self.subTest(tag=tag):
				expected = "Letter" if tag.endswith(("-US", "-CA")) else "A4"
				self.assertEqual(session_locale.regional_formats(tag)["paper_size"], expected)

	def test_formats_from_cldr(self):
		cases = {
			"en-GB": ("dd/mm/yyyy", "#,###.##", "GBP", "Monday", "h23"),
			"en-CA": ("yyyy-mm-dd", "#,###.##", "CAD", "Sunday", "h12"),
			"fr-CA": ("yyyy-mm-dd", "# ###,##", "CAD", "Sunday", "h23"),
			# CLDR writes 1'234,56. Frappe has no such option, so the comma decimal mark is kept.
			"fr-CH": ("dd.mm.yyyy", "# ###,##", "CHF", "Monday", "h23"),
			"it-CH": ("dd.mm.yyyy", "#'###.##", "CHF", "Monday", "h23"),
			"sv-SE": ("yyyy-mm-dd", "# ###,##", "SEK", "Monday", "h23"),
			"nb-NO": ("dd.mm.yyyy", "# ###,##", "NOK", "Monday", "h23"),
			"fi-FI": ("dd.mm.yyyy", "# ###,##", "EUR", "Monday", "h23"),
			"fr-FR": ("dd/mm/yyyy", "# ###,##", "EUR", "Monday", "h23"),
			"de-DE": ("dd.mm.yyyy", "#.###,##", "EUR", "Monday", "h23"),
			"es-ES": ("dd/mm/yyyy", "#.###,##", "EUR", "Monday", "h23"),
			"en-AU": ("dd/mm/yyyy", "#,###.##", "AUD", "Monday", "h12"),
		}
		for tag, (date_format, number_format, currency, first_day, hour_cycle) in cases.items():
			with self.subTest(tag=tag):
				formats = session_locale.regional_formats(tag)
				self.assertEqual(formats["date_format"], date_format)
				self.assertEqual(formats["number_format"], number_format)
				self.assertEqual(formats["currency"], currency)
				self.assertEqual(formats["first_day_of_the_week"], first_day)
				self.assertEqual(formats["hour_cycle"], hour_cycle)

	def test_turkey_keeps_the_site_defaults(self):
		tree = ast.parse(TURKEY_SETUP.read_text(encoding="utf-8"))
		settings = next(
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SYSTEM_SETTINGS"
		)
		formats = session_locale.regional_formats("tr-TR")
		for field in ("date_format", "time_format", "number_format", "currency", "first_day_of_the_week"):
			with self.subTest(field=field):
				self.assertEqual(formats[field], settings[field])
		self.assertEqual(formats["paper_size"], "A4")

	def test_locale_without_a_row_uses_its_language_then_en_gb(self):
		self.assertEqual(session_locale.regional_formats("de-AT")["locale"], "de-DE")
		self.assertEqual(session_locale.regional_formats("fr")["locale"], "fr-FR")
		self.assertEqual(session_locale.regional_formats("it")["locale"], "it-CH")
		self.assertEqual(session_locale.regional_formats("pl-PL")["locale"], "en-GB")
		self.assertEqual(session_locale.regional_formats(None)["locale"], "en-GB")

	def test_closed_language_is_still_skipped(self):
		locale = self.locale(
			user="ccp334-closed@example.test", user_language="tr-TR", form={"_lang": "pl-PL"}
		)

		self.assertEqual(locale["language_tag"], "tr-TR")


class LanguageRecord(dict):
	"""A Frappe Language record of the test site. `save` counts the writes."""

	def __init__(self, site, **values):
		super().__init__(values)
		self._site = site

	def update(self, values=(), **more):
		super().update(values, **more)

	def save(self, ignore_permissions=False):
		self._site.saved.append(self["language_code"])


class LanguageSite:
	"""The Language table of one test site."""

	def __init__(self, records: dict[str, dict]):
		self.records = {
			code: LanguageRecord(self, language_code=code, **row) for code, row in records.items()
		}
		self.saved: list[str] = []
		self.inserted: list[str] = []
		self.defaults: dict[str, str] = {}
		self.db = SimpleNamespace(
			exists=lambda doctype, name: name in self.records,
			get_default=self.defaults.get,
			set_default=self.defaults.__setitem__,
		)

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			values = dict(doctype)
			site = self

			class NewRecord:
				def insert(self, ignore_permissions=False):
					site.records[values["language_code"]] = LanguageRecord(site, **values)
					site.inserted.append(values["language_code"])

			return NewRecord()
		return self.records[name]


class TestMarketLanguageSetup(unittest.TestCase):
	def test_missing_market_languages_are_created_with_their_formats(self):
		# A new site: Frappe ships de and en-US, en-US is disabled. en-AU does not exist.
		site = LanguageSite(
			{
				"de": {"language_name": "Deutsch", "enabled": 1},
				"en-US": {"language_name": "English (United States)", "enabled": 0},
			}
		)
		market_languages.MarketLanguageSetup(site).ensure()

		en_au = site.records["en-AU"]
		self.assertEqual(en_au["enabled"], 1)
		self.assertEqual(en_au["based_on"], "en")
		self.assertEqual(en_au["date_format"], "dd/mm/yyyy")
		self.assertEqual(en_au["number_format"], "#,###.##")
		self.assertEqual(en_au["first_day_of_the_week"], "Monday")
		en_us = site.records["en-US"]
		self.assertEqual(en_us["enabled"], 1)
		self.assertEqual(en_us["first_day_of_the_week"], "Sunday")
		self.assertEqual(en_us["date_format"], "mm/dd/yyyy")
		self.assertEqual(set(site.inserted), {"en", "tr", "tr-TR", "en-GB", "en-CA", "en-AU"})

	def test_the_setup_opens_no_closed_language(self):
		site = LanguageSite({"de": {"language_name": "Deutsch", "enabled": 0}})
		market_languages.MarketLanguageSetup(site).ensure()

		self.assertEqual(
			site.records["de"], {"language_code": "de", "language_name": "Deutsch", "enabled": 0}
		)
		self.assertEqual(set(site.records), {"de", "en", "tr", *OPEN_LOCALES})

	def test_a_format_changed_by_an_administrator_stays(self):
		site = LanguageSite(
			{"en-AU": {"language_name": "English (Australia)", "enabled": 1, "date_format": "yyyy-mm-dd"}}
		)
		market_languages.MarketLanguageSetup(site).ensure()

		self.assertEqual(site.records["en-AU"]["date_format"], "yyyy-mm-dd")
		self.assertEqual(site.records["en-AU"]["number_format"], "#,###.##")

	def test_second_run_writes_nothing(self):
		site = LanguageSite({})
		setup = market_languages.MarketLanguageSetup(site)
		setup.ensure()
		site.saved.clear()
		site.inserted.clear()

		self.assertEqual(setup.ensure(), [])
		self.assertEqual((site.saved, site.inserted), ([], []))

	def test_a_language_an_administrator_turned_off_stays_off(self):
		site = LanguageSite({})
		setup = market_languages.MarketLanguageSetup(site)
		setup.ensure()
		site.records["en-AU"]["enabled"] = 0
		site.records["tr"]["enabled"] = 0

		setup.ensure()

		self.assertEqual((site.records["en-AU"]["enabled"], site.records["tr"]["enabled"]), (0, 0))
		self.assertEqual(site.defaults, {market_languages.OPENED_KEY: "1"})

	def test_every_market_locale_has_a_name(self):
		self.assertEqual(set(market_languages.LANGUAGE_NAMES), set(MARKET_LOCALES))

	def test_install_and_migrate_run_the_setup(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		hooks = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign)
			and isinstance(node.targets[0], ast.Name)
			and node.targets[0].id in {"after_install", "after_migrate"}
		}
		for event in ("after_install", "after_migrate"):
			with self.subTest(event=event):
				self.assertEqual(hooks[event].count("platform_core.config.market_languages.ensure"), 1)


class TestAppCatalogues(unittest.TestCase):
	"""The installed platform_core app keeps the draft catalogue of each closed language."""

	def test_platform_core_keeps_the_draft_catalogues(self):
		for language in DRAFT_LANGUAGES:
			path = PACKAGE / "translations" / f"{language}.csv"
			with self.subTest(language=language):
				self.assertTrue(path.is_file(), f"{path} is missing")
				# A missing line shows the English source text. A present line must be a whole translation.
				for row in csv.reader(path.read_text(encoding="utf-8").splitlines()):
					self.assertEqual(len(row), 3, row)
					self.assertTrue(row[0].strip() and row[1].strip(), row)


# A bench installs the apps without the contracts folder and without press_tr.
@unittest.skipUnless(CONTRACT.is_file(), "contracts/locales.json is only in the repository checkout")
class TestContractAndFiles(unittest.TestCase):
	def setUp(self):
		self.contract = json.loads(CONTRACT.read_text(encoding="utf-8"))

	def test_contract_opens_only_english_and_turkish(self):
		self.assertEqual(self.contract["open_languages"], ["en", "tr"])
		self.assertEqual(list(locale_chain.OPEN_LANGUAGES), self.contract["open_languages"])

	def test_app_table_is_a_copy_of_the_contract(self):
		copy = json.loads(TABLE_COPY.read_text(encoding="utf-8"))
		contract_table = self.contract["locale_formats"]
		self.assertEqual(copy["locales"], contract_table["locales"])
		self.assertEqual(copy["language_defaults"], contract_table["language_defaults"])
		self.assertEqual(tuple(contract_table["locales"]), MARKET_LOCALES)

	def test_every_open_language_has_a_default_locale_in_the_table(self):
		table = self.contract["locale_formats"]
		for language in self.contract["open_languages"]:
			with self.subTest(language=language):
				self.assertIn(table["language_defaults"][language], table["locales"])

	def test_every_app_keeps_the_draft_catalogues(self):
		for app, pattern in TRANSLATION_FILES.items():
			for language in DRAFT_LANGUAGES:
				path = APPS / app / pattern.format(language=language)
				with self.subTest(path=str(path.relative_to(ROOT))):
					self.assertTrue(path.is_file(), f"{path} is missing")
					text = path.read_text(encoding="utf-8")
					if path.suffix == ".csv":
						# A missing line shows the English source text. A present line must be whole.
						for row in csv.reader(text.splitlines()):
							self.assertEqual(len(row), 3, row)
							self.assertTrue(row[0].strip() and row[1].strip(), row)
					else:
						self.assertIn(f'"Language: {language}\\n"', text)
						self.assertNotIn('\nmsgid "', text.split("\n\n", 1)[-1])


if __name__ == "__main__":
	unittest.main()
