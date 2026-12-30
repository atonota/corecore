"""GILT: the bootstrap fills the locale fields of the contract (AJA-1767, AJA-1732).

The user setting comes first, then the tenant setting, then en-GB (Decision 44).
"""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_system_timezone

from platform_core import locale_chain, market_gate
from platform_core.shell import session_locale
from platform_core.shell.bootstrap import _bootstrap_cache_key, compact_bootstrap, get_bootstrap
from platform_core.shell.cache import bump_permission_version
from platform_core.tests.test_shell_contract import SCHEMA_FILE, matches

LOCALE_FIELDS = {
	"formatting_preferences",
	"content_language",
	"jurisdiction",
	"language_tag",
	"language",
	"region",
	"time_zone",
	"transaction_currency",
	"display_currency",
	"settlement_currency",
	"reporting_currency",
	"billing_country",
	"measurement_system",
	"text_direction",
	"trend_colors",
	"density_hint",
	"selected_market",
	"open_markets",
	"fallback_chain",
	"formats",
}


class TestSessionLocale(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.components = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
		self.user = frappe.session.user
		self.keep_user_value("language")
		self.keep_user_value("time_zone")
		self.keep_tenant_language()
		for key in (
			"market",
			"country",
			"measurement_system",
			"density_hint",
			"formatting_preferences",
			"content_language",
			"jurisdiction",
		):
			self.keep_default(key, self.user)
		for key in (
			"market",
			"transaction_currency",
			"display_currency",
			"settlement_currency",
			"reporting_currency",
			"billing_country",
		):
			self.keep_default(key, "__default")
		bump_permission_version()

	def keep_user_value(self, field):
		previous = frappe.db.get_value("User", self.user, field)
		self.addCleanup(frappe.db.set_value, "User", self.user, field, previous)

	def keep_tenant_language(self):
		previous = frappe.db.get_single_value("System Settings", "language")
		self.addCleanup(frappe.db.set_single_value, "System Settings", "language", previous)

	def keep_default(self, key, parent):
		previous = frappe.db.get_default(key, parent)
		self.addCleanup(self.restore_default, key, parent, previous)
		frappe.db.set_default(key, None, parent)

	@staticmethod
	def restore_default(key, parent, previous):
		frappe.db.set_default(key, previous, parent)

	def set_languages(self, user_language, tenant_language):
		frappe.db.set_value("User", self.user, "language", user_language)
		frappe.db.set_single_value("System Settings", "language", tenant_language)

	def locale(self):
		bump_permission_version()
		return get_bootstrap(self.user)["locale"]

	def test_empty_user_and_tenant_settings_give_en_gb(self):
		self.set_languages(None, None)
		locale = self.locale()
		self.assertEqual(locale["language_tag"], "en-GB")
		self.assertEqual(locale["language"], "en")
		self.assertEqual(locale["region"], "GB")

	def test_user_setting_comes_before_tenant_setting(self):
		self.set_languages(None, "tr")
		self.assertEqual(self.locale()["language_tag"], "tr")
		self.set_languages("en-US", "tr")
		self.assertEqual(self.locale()["language_tag"], "en-US")

	def test_closed_user_language_gives_the_company_language_then_en_gb(self):
		self.set_languages("de-DE", "tr")
		self.assertEqual(self.locale()["language_tag"], "tr")
		self.set_languages("de-DE", None)
		self.assertEqual(self.locale()["language_tag"], "en-GB")

	def test_each_locale_value_is_a_separate_field(self):
		# American English interface, Turkish billing address and euro prices in the same session.
		self.set_languages("en-US", None)
		frappe.db.set_value("User", self.user, "time_zone", "Europe/Istanbul")
		frappe.db.set_default("billing_country", "TR")
		frappe.db.set_default("transaction_currency", "EUR")
		payload = get_bootstrap(self.user)
		locale = payload["locale"]
		self.assertEqual(set(locale), LOCALE_FIELDS)
		self.assertEqual(
			locale,
			{
				"language_tag": "en-US",
				"language": "en",
				"formatting_preferences": {},
				"content_language": "en",
				"jurisdiction": None,
				"region": "US",
				"time_zone": "Europe/Istanbul",
				"transaction_currency": "EUR",
				"display_currency": "EUR",
				"settlement_currency": "EUR",
				"reporting_currency": "EUR",
				"billing_country": "TR",
				"measurement_system": "metric",
				"text_direction": "ltr",
				"trend_colors": {"increase": "green", "decrease": "red"},
				"density_hint": "comfortable",
				"selected_market": "TR",
				"open_markets": ["TR"],
				"fallback_chain": ["en-US", "en", "en-GB"],
				"formats": {
					"locale": "en-US",
					"date_format": "mm/dd/yyyy",
					"time_format": "HH:mm",
					"hour_cycle": "h12",
					"number_format": "#,###.##",
					"currency": "USD",
					"first_day_of_the_week": "Sunday",
					"paper_size": "Letter",
				},
			},
		)
		self.assertTrue(matches(locale, self.components["Locale"], self.components), locale)

	def test_invalid_stored_time_zone_falls_back_to_the_site_time_zone(self):
		frappe.db.set_value("User", self.user, "time_zone", "Mars/Olympus_Mons")
		self.assertEqual(self.locale()["time_zone"], get_system_timezone())

	def test_country_selects_the_measurement_system(self):
		# The language region never decides. A user without a country gets metric (CC-P247).
		self.set_languages("en-US", None)
		self.assertEqual(self.locale()["measurement_system"], "metric")
		frappe.db.set_default("country", "US", self.user)
		self.assertEqual(self.locale()["measurement_system"], "imperial")
		frappe.db.set_default("country", "TR", self.user)
		self.assertEqual(self.locale()["measurement_system"], "metric")

	def test_script_region_and_choice_give_direction_colours_and_density(self):
		# CC-P275: the language script gives the direction. The country gives colours and density.
		# Arabic is closed for users. The test opens it to keep the direction rule checked.
		opened = patch.object(locale_chain, "OPEN_LANGUAGES", ("en", "tr", "ar"))
		opened.start()
		self.addCleanup(opened.stop)
		self.set_languages("ar-EG", None)
		frappe.db.set_default("country", "JP", self.user)
		locale = self.locale()
		self.assertEqual(locale["text_direction"], "rtl")
		self.assertEqual(locale["trend_colors"], {"increase": "red", "decrease": "green"})
		self.assertEqual(locale["density_hint"], "compact")
		session_locale.set_density_hint(self.user, "comfortable")
		self.assertEqual(self.locale()["density_hint"], "comfortable")

	def test_user_choice_of_metric_wins_over_country_gb(self):
		frappe.db.set_default("country", "GB", self.user)
		session_locale.set_measurement_system(self.user, "metric")
		self.assertEqual(frappe.db.get_default("measurement_system", self.user), "metric")
		self.assertEqual(self.locale()["measurement_system"], "metric")

	def test_unknown_measurement_choice_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			session_locale.set_measurement_system(self.user, "us")

	def test_market_that_is_not_open_is_null(self):
		frappe.db.set_default("market", "DE", self.user)
		locale = self.locale()
		self.assertIsNone(locale["selected_market"])
		self.assertEqual(locale["open_markets"], ["TR"])

	def open_markets_setting(self, markets):
		"""Point the market gate at a setting file that lists these markets (AJA-1932)."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		setting = Path(folder.name) / "open_markets.json"
		setting.write_text(json.dumps({"open_markets": markets}), encoding="utf-8")
		return patch.object(market_gate, "SETTING_FILE", setting)

	def test_open_markets_follow_the_market_gate_setting(self):
		# AJA-1932: the bootstrap and the purchase gate read one list. A second list drifts.
		frappe.db.set_default("market", "DE", self.user)
		with self.open_markets_setting(["TR", "DE"]):
			locale = self.locale()
			self.assertEqual(market_gate.open_markets(), ["TR", "DE"])
		self.assertEqual(locale["open_markets"], ["TR", "DE"])
		self.assertEqual(locale["selected_market"], "DE")
		self.assertEqual(locale["transaction_currency"], "EUR")
		self.assertFalse(hasattr(session_locale, "OPEN_MARKETS"))

	def test_cache_key_contains_language_market_and_currency(self):
		with self.open_markets_setting(["TR", "DE"]):
			frappe.db.set_default("market", "TR", self.user)
			turkey = get_bootstrap(self.user)
			frappe.db.set_default("market", "DE", self.user)
			germany = get_bootstrap(self.user)
		# No permission bump between the calls: a shared cache entry would return TR again.
		self.assertEqual(turkey["locale"]["selected_market"], "TR")
		self.assertEqual(germany["locale"]["selected_market"], "DE")
		self.assertEqual(turkey["locale"]["transaction_currency"], "TRY")
		self.assertEqual(germany["locale"]["transaction_currency"], "EUR")
		self.assertNotEqual(turkey["meta_hash"], germany["meta_hash"])

		version, roles = "1", ["System Manager"]
		base = {**turkey["locale"]}
		keys = {
			_bootstrap_cache_key(version, "en", roles, base),
			_bootstrap_cache_key(version, "en", roles, {**base, "language_tag": "de-DE"}),
			_bootstrap_cache_key(version, "en", roles, {**base, "selected_market": "DE"}),
			_bootstrap_cache_key(version, "en", roles, {**base, "transaction_currency": "EUR"}),
		}
		self.assertEqual(len(keys), 4)

	def test_compact_bootstrap_keeps_the_locale(self):
		payload = get_bootstrap(self.user)
		self.assertEqual(compact_bootstrap(payload)["locale"], payload["locale"])
