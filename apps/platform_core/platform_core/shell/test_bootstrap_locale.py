"""GILT step 2b: the bootstrap carries the user's locale formats and the enabled languages."""

import json
from unittest.mock import patch

import frappe
from frappe.locale import get_date_format, get_first_day_of_the_week, get_time_format
from frappe.tests import IntegrationTestCase

from platform_core.shell.bootstrap import compact_bootstrap, get_bootstrap
from platform_core.shell.cache import bump_permission_version
from platform_core.tests.test_shell_contract import SCHEMA_FILE, matches

DISABLED_SAMPLE = "en-AU"
CLOSED_SAMPLE = "de"


def save_site_formats(values):
	# frappe.locale reads the date format from the site defaults; saving System Settings writes them.
	settings = frappe.get_single("System Settings")
	settings.update(values)
	settings.save()


def _clear_language_caches():
	frappe.cache.delete_value("languages_with_name")
	frappe.client_cache.delete_value("languages")


class TestBootstrapLocale(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.components = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
		bump_permission_version()

	def test_formatting_takes_date_time_and_week_from_the_user_language(self):
		# Frappe 16 reads these from the Language record first, then System Settings (frappe/locale.py).
		previous = frappe.db.get_value("Language", "tr", "date_format")
		frappe.db.set_value("Language", "tr", "date_format", "dd.mm.yyyy")
		self.addCleanup(frappe.db.set_value, "Language", "tr", "date_format", previous)
		with patch.object(frappe.local, "lang", "tr"):
			payload = get_bootstrap(frappe.session.user)
			formatting = payload["formatting"]
			self.assertEqual(formatting["date_format"], "dd.mm.yyyy")
			self.assertEqual(formatting["date_format"], get_date_format("tr"))
			self.assertEqual(formatting["time_format"], get_time_format("tr"))
			self.assertEqual(formatting["first_day_of_the_week"], get_first_day_of_the_week("tr"))
		self.assertTrue(matches(formatting, self.components["Formatting"], self.components), formatting)

	def test_market_language_record_gives_its_regional_formats(self):
		# CC-P334: migrate opens en-US with its own formats. The number format comes from the record too.
		from platform_core.config.market_languages import MarketLanguageSetup
		from platform_core.shell.session_locale import regional_formats

		MarketLanguageSetup().ensure()
		_clear_language_caches()
		american = regional_formats("en-US")
		with patch.object(frappe.local, "lang", "en-US"):
			formatting = get_bootstrap(frappe.session.user)["formatting"]
		for field in ("date_format", "time_format", "number_format", "first_day_of_the_week"):
			with self.subTest(field=field):
				self.assertEqual(formatting[field], american[field])
		self.assertEqual(formatting["date_format"], "mm/dd/yyyy")
		self.assertTrue(matches(formatting, self.components["Formatting"], self.components), formatting)

	def test_site_formatting_is_used_without_a_language_date_override(self):
		settings = "System Settings"
		previous = {
			field: frappe.db.get_single_value(settings, field) for field in ("date_format", "number_format")
		}
		self.addCleanup(frappe.clear_cache)
		self.addCleanup(save_site_formats, previous)
		previous_date = frappe.db.get_value("Language", "tr", "date_format")
		self.addCleanup(frappe.db.set_value, "Language", "tr", "date_format", previous_date)
		frappe.db.set_value("Language", "tr", "date_format", None)

		with patch.object(frappe.local, "lang", "tr"):
			for date_format, number_format in (("yyyy-mm-dd", "#,###.##"), ("dd.mm.yyyy", "#.###,##")):
				with self.subTest(date_format=date_format, number_format=number_format):
					save_site_formats({"date_format": date_format, "number_format": number_format})
					frappe.clear_cache()
					bump_permission_version()
					formatting = get_bootstrap(frappe.session.user)["formatting"]
					self.assertEqual(formatting["date_format"], date_format)
					self.assertEqual(formatting["number_format"], number_format)

	def test_languages_list_only_enabled_records_of_open_languages(self):
		from platform_core.config.market_languages import MarketLanguageSetup

		MarketLanguageSetup().ensure()
		self.assertTrue(
			frappe.db.exists("Language", DISABLED_SAMPLE), "The sample language record must exist."
		)
		previous_enabled = frappe.db.get_value("Language", DISABLED_SAMPLE, "enabled")
		self.addCleanup(_clear_language_caches)
		self.addCleanup(frappe.db.set_value, "Language", DISABLED_SAMPLE, "enabled", previous_enabled)
		frappe.db.set_value("Language", DISABLED_SAMPLE, "enabled", 0)
		closed_enabled = frappe.db.get_value("Language", CLOSED_SAMPLE, "enabled")
		self.addCleanup(frappe.db.set_value, "Language", CLOSED_SAMPLE, "enabled", closed_enabled)
		frappe.db.set_value("Language", CLOSED_SAMPLE, "enabled", 1)
		_clear_language_caches()
		languages = get_bootstrap(frappe.session.user)["languages"]
		enabled = frappe.get_all("Language", fields=["name", "language_name"], filters={"enabled": 1})
		self.assertEqual(
			sorted((row["code"], row["name"]) for row in languages),
			sorted(
				(row.name, row.language_name) for row in enabled if row.name.partition("-")[0] in {"en", "tr"}
			),
		)
		codes = [row["code"] for row in languages]
		self.assertNotIn(DISABLED_SAMPLE, codes)
		# An enabled record of a closed language is not offered either.
		self.assertNotIn(CLOSED_SAMPLE, codes)
		self.assertIn("tr", codes)
		self.assertIn("en", codes)
		for row in languages:
			self.assertTrue(matches(row, self.components["Language"], self.components), row)

	def test_compact_bootstrap_keeps_formatting_and_languages(self):
		payload = get_bootstrap(frappe.session.user)
		summary = compact_bootstrap(payload)
		self.assertEqual(summary["formatting"], payload["formatting"])
		self.assertEqual(summary["languages"], payload["languages"])
