# SPDX-License-Identifier: MIT
"""Exercise the model gateway with the fixture provider and the app's translations."""

import unittest
from unittest.mock import patch

import frappe
from frappe.translate import get_translations_from_csv

from platform_core.tests.test_cc_152 import FixtureProvider, Sandbox


class ModelDisclosureTests(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(FixtureProvider, "sent", []))
		self.sandbox = self.enterContext(Sandbox({"Fixture Reader"}))
		self.enterContext(patch.object(frappe.db, "get_default", return_value="TR"))
		self.enterContext(patch.object(frappe.local, "lang", "en"))
		self.enterContext(
			patch(
				"frappe.translate.get_all_translations",
				side_effect=lambda lang: get_translations_from_csv(lang, "platform_core"),
			)
		)

	def test_cc_p296_a_gateway_marks_ai_response(self):
		answer = self.sandbox.ask()
		self.assertIs(answer["ai_generated"], True)
		self.assertEqual(answer["disclosure_key"], "ai_generated")
		self.assertEqual(answer["disclosure_text"], "AI generated this response.")

	def test_cc_p296_b_cached_response_uses_turkish_for_current_user(self):
		self.sandbox.ask()
		frappe.local.lang = "tr"
		answer = self.sandbox.ask()
		self.assertEqual(len(FixtureProvider.sent), 1)
		self.assertEqual(answer["disclosure_text"], "Bu yanıtı yapay zekâ oluşturdu.")  # noqa: RUF001

	def test_unlisted_market_keeps_marker_without_notice(self):
		with patch.object(frappe.db, "get_default", return_value="GB"):
			answer = self.sandbox.ask()
		self.assertIs(answer["ai_generated"], True)
		self.assertNotIn("disclosure_text", answer)
