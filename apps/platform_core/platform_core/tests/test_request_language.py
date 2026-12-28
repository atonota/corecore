# SPDX-License-Identifier: MIT
"""A user who picked a language before it closed gets one language on the whole answer (D-19)."""

import csv
import io
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.background_jobs import execute_job

from platform_core.config.market_languages import CLOSED_KEY, MarketLanguageSetup
from platform_core.invoice_export import CsvTableWriter
from platform_core.request_language import keep_open_language
from platform_core.shell.bootstrap import get_bootstrap
from platform_core.shell.cache import bump_permission_version
from platform_core.shell.list_export import ExportQuery, csv_layout
from platform_core.shell.session_locale import locale_format_table, user_decimal_mark


def translated_text():
	return frappe._("Western Asia")


class TestRequestLanguage(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		user = frappe.session.user
		self.addCleanup(
			frappe.db.set_value, "User", user, "language", frappe.db.get_value("User", user, "language")
		)
		self.addCleanup(
			frappe.db.set_single_value,
			"System Settings",
			"language",
			frappe.db.get_single_value("System Settings", "language"),
		)

	def choose(self, user_language, company_language):
		frappe.db.set_value("User", frappe.session.user, "language", user_language)
		frappe.db.set_single_value("System Settings", "language", company_language)
		# Frappe starts the request with the stored language.
		frappe.local.lang = user_language
		keep_open_language()
		bump_permission_version()

	def test_closed_language_gives_one_company_language_everywhere(self):
		self.choose("de", "tr")
		self.assertEqual(frappe.local.lang, "tr")
		self.assertEqual(frappe._("Western Asia"), "Batı Asya")  # noqa: RUF001
		payload = get_bootstrap(frappe.session.user)
		self.assertEqual(payload["user"]["language"], "tr")
		self.assertEqual(payload["locale"]["language_tag"], "tr")
		self.assertEqual(payload["locale"]["formats"]["locale"], "de-DE")
		self.assertEqual(payload["formatting"]["number_format"], frappe.locale.get_number_format("tr").string)

	def test_closed_user_and_company_languages_give_english(self):
		self.choose("de", "fr")
		self.assertEqual(frappe.local.lang, "en-GB")
		self.assertEqual(frappe._("Western Asia"), "Western Asia")

	def test_closed_language_keeps_its_date_and_number_formats(self):
		for user_language, company_language, expected in (
			("de", "en", "de-DE"),
			("de-CH", "tr", "de-CH"),
			(None, "fr", "fr-FR"),
			("en-US", "de", "en-US"),
			("tr", "de", "tr-TR"),
			("pl", "tr", "tr-TR"),
		):
			with self.subTest(user=user_language, company=company_language):
				self.choose(user_language, company_language)
				formats = get_bootstrap(frappe.session.user)["locale"]["formats"]
				self.assertEqual(formats["locale"], expected)

	def test_exported_file_uses_the_decimal_mark_of_the_screen(self):
		for user_language, company_language, mark in (
			("de", "en-GB", ","),
			("de-CH", "en-GB", "."),
			("fr-CA", "en-GB", ","),
			("fr-CH", "en-GB", ","),
			("en-US", "de", "."),
			("tr", "en", ","),
			("tr-TR", "en", ","),
		):
			with self.subTest(user=user_language, company=company_language):
				self.choose(user_language, company_language)
				self.assertEqual(user_decimal_mark(frappe.session.user), mark)
				formats = get_bootstrap(frappe.session.user)["locale"]["formats"]
				self.assertIn(f"{mark}##", formats["number_format"][-3:])

	def test_exported_numbers_read_back_unchanged_in_every_region(self):
		number = Decimal("1234.567")
		_defaults, locales = locale_format_table()
		for language_tag in sorted({*locales, "en-US", "de-DE", "hi-IN", "tr-TR"}):
			with self.subTest(language=language_tag):
				self.choose(language_tag, "en-GB")
				mark = user_decimal_mark(frappe.session.user)
				layout = csv_layout(ExportQuery(doctype="User"), mark)
				# A spreadsheet of the region expects ";" next to a comma mark, and "," next to a point.
				self.assertIn((layout.delimiter, layout.decimal_separator), {(";", ","), (",", ".")})
				text = CsvTableWriter(layout).text([["a", number, "b"]])
				cells = next(csv.reader(io.StringIO(text), delimiter=layout.delimiter))
				self.assertEqual(cells, ["a", f"1234{mark}567", "b"])

	def test_open_language_stays_as_frappe_chose_it(self):
		for language in ("en", "tr", "en-US"):
			with self.subTest(language=language):
				frappe.local.lang = language
				keep_open_language()
				self.assertEqual(frappe.local.lang, language)

	def test_background_job_of_a_closed_language_user_writes_the_company_language(self):
		self.choose("de", "tr")
		job = "platform_core.tests.test_request_language.translated_text"
		for method, kwargs in (
			(job, {}),
			(
				"platform_core.sdk.jobs.run_site_job",
				{"job_site": frappe.local.site, "job_method": job, "job_language": "de"},
			),
		):
			with self.subTest(method=method):
				# A worker starts with the language of the site configuration.
				frappe.local.lang = "en"
				self.addCleanup(setattr, frappe.local, "job", getattr(frappe.local, "job", None))
				answer = execute_job(
					frappe.local.site, method, None, "job", kwargs, user=frappe.session.user, is_async=False
				)
				self.assertEqual(answer, "Batı Asya")  # noqa: RUF001

	def test_hook_runs_before_texts_and_after_credentials(self):
		hook = "platform_core.request_language.keep_open_language"
		before = frappe.get_hooks("before_request")
		self.assertLess(
			before.index(hook), before.index("platform_core.identity.login_policy.before_request")
		)
		auth = frappe.get_hooks("auth_hooks")
		self.assertGreater(auth.index(hook), auth.index("platform_core.ai.oauth.authenticate_request"))

	def test_closed_records_are_disabled_once_and_a_user_can_still_be_saved(self):
		previous = {
			row.name: row.enabled for row in frappe.get_all("Language", fields=["name", "enabled"], limit=0)
		}
		self.addCleanup(self.restore_languages, previous)
		self.addCleanup(frappe.db.set_default, CLOSED_KEY, frappe.db.get_default(CLOSED_KEY))
		frappe.db.set_default(CLOSED_KEY, None)
		frappe.db.set_value("Language", ["name", "in", ["de", "fr"]], "enabled", 1)
		closed = MarketLanguageSetup().close_once()
		self.assertLessEqual({"de", "fr"}, set(closed))
		enabled = frappe.get_all("Language", filters={"enabled": 1}, pluck="name", limit=0)
		self.assertEqual({code.partition("-")[0] for code in enabled}, {"en", "tr"})
		self.assertEqual(set(previous) - set(frappe.get_all("Language", pluck="name", limit=0)), set())
		# An administrator's later choice stays.
		frappe.db.set_value("Language", "de", "enabled", 1)
		self.assertEqual(MarketLanguageSetup().close_once(), [])
		self.assertTrue(frappe.db.get_value("Language", "de", "enabled"))
		frappe.db.set_value("Language", "de", "enabled", 0)
		user = frappe.get_doc("User", "Guest")
		user.language = "de"
		user.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("User", "Guest", "language"), "de")

	@staticmethod
	def restore_languages(previous):
		for name, enabled in previous.items():
			frappe.db.set_value("Language", name, "enabled", enabled)
