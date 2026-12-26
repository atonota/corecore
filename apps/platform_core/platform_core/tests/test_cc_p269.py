# SPDX-License-Identifier: MIT
"""Independent locale preferences through the shell bootstrap endpoint."""

import unittest

from platform_core.tests.test_cc_p247 import CCP247Sandbox
from platform_core.time_values import CalendarDay


class TestLocalePreferences(unittest.TestCase):
	def site(self, tag):
		return CCP247Sandbox("cc-p269.test", "reader@cc-p269.test", tag, "TR")

	def test_hour_cycle_and_first_weekday(self):
		payload = self.site("en-u-hc-h23-fw-mon").open_panel()
		locale = payload["locale"]
		self.assertEqual(locale["language_tag"], "en-u-hc-h23-fw-mon")
		self.assertEqual(locale["formatting_preferences"], {"hc": "h23", "fw": "mon"})
		self.assertIn("formatting", payload)
		self.assertEqual(payload["user"]["language"], "en")

	def test_content_language_and_jurisdiction_are_independent(self):
		site = self.site("en")
		site.db.set_default("billing_country", "TR")
		before = site.open_panel()["locale"]
		site.db.set_default("content_language", "de", site.user)
		site.db.set_default("jurisdiction", "GB", site.user)
		after = site.open_panel()["locale"]
		self.assertEqual(after, {**before, "content_language": "de", "jurisdiction": "GB"})
		self.assertEqual(after["language"], "en")
		self.assertEqual(after["billing_country"], "TR")

	def test_calendar_changes_display_only(self):
		locale = self.site("ar-SA-u-ca-islamic").open_panel()["locale"]
		self.assertEqual(locale["formatting_preferences"]["ca"], "islamic")
		self.assertEqual(locale["region"], "SA")
		self.assertEqual(CalendarDay.parse("2024-02-29").to_api(), "2024-02-29")

	def test_user_overrides_only_valid_keys(self):
		site = self.site("EN_us_U_ms-ussystem-nu-arab-ca-islamic-civil")
		site.db.set_default("formatting_preferences", '{"nu":"latn","hc":"bad"}', site.user)
		locale = site.open_panel()["locale"]
		self.assertEqual(
			locale["formatting_preferences"], {"nu": "latn", "ms": "ussystem", "ca": "islamic-civil"}
		)
		self.assertEqual(locale["measurement_system"], "metric")

	def test_malformed_extensions_fall_back(self):
		for tag in ("de-u", "de-u-hc", "de-u-hc-h23-hc-h12", "de-u-ca-!"):
			with self.subTest(tag=tag):
				self.assertEqual(self.site(tag).open_panel()["locale"]["language_tag"], "en-GB")
