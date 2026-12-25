# SPDX-License-Identifier: MIT
"""Turkish search pairs dotted and dotless letters by the language's case rule (CC-158).

The tests call the shell module's public API, as other platform_core modules do.
Each case has its own input, so one example cannot affect the other.
"""

import unittest

from platform_core.shell.api import fold_search_text, search_text_matches


class TurkishSearchTest(unittest.TestCase):
	def test_cc_158_a_izmir_matches_both_ways(self):
		self.assertTrue(search_text_matches("izmir", "İzmir", "tr-TR"))
		self.assertTrue(search_text_matches("İZMİR", "izmir ili", "tr-TR"))
		self.assertEqual(fold_search_text("İzmir", "tr-TR"), fold_search_text("izmir", "tr-TR"))

	def test_cc_158_b_dotless_and_dotted_i_stay_apart(self):
		# In Turkish the dotless capital I pairs with the dotless i, never with the dotted i.
		self.assertFalse(search_text_matches("isparta", "ISPARTA", "tr-TR"))
		self.assertFalse(search_text_matches("I", "izmir", "tr-TR"))
		self.assertFalse(search_text_matches("ılık", "İLİK", "tr-TR"))
		self.assertTrue(search_text_matches("ılık", "ILIK", "tr-TR"))
		self.assertTrue(search_text_matches("ISPARTA", "ısparta", "tr"))

	def test_query_and_title_use_the_same_rule(self):
		# A capital I with a combining dot above reads the same as the composed dotted capital I.
		self.assertTrue(search_text_matches("İzmir", "izmir", "tr-TR"))
		self.assertTrue(search_text_matches("  izmir ", "Yeni İzmir Yolu", "tr-TR"))
		self.assertEqual(fold_search_text("IĞDIR ÇİĞ ŞÖĞÜ", "tr-TR"), "ığdır çiğ şöğü")

	def test_language_picks_the_case_rule(self):
		self.assertTrue(search_text_matches("isparta", "ISPARTA", "en-GB"))
		self.assertEqual(fold_search_text("IRMAK", "en-GB"), "irmak")
		self.assertEqual(fold_search_text("IRMAK", "az"), "ırmak")
		self.assertEqual(fold_search_text("IRMAK", "not a tag"), "irmak")

	def test_non_text_is_rejected(self):
		for raw in (None, 12, b"izmir"):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				search_text_matches(raw, "izmir", "tr-TR")


if __name__ == "__main__":
	unittest.main()
