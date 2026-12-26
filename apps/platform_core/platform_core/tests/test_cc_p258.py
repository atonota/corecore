# SPDX-License-Identifier: MIT
"""Search through the public shell API."""

import unittest
from unittest.mock import patch

import frappe

from platform_core.shell.api import DefaultSearchAnalyzer, search_text_matches


class SearchTest(unittest.TestCase):
	def test_turkish_suffixes(self):
		self.assertTrue(search_text_matches("kitaplardan", "Kitap", "tr-TR"))
		self.assertFalse(search_text_matches("kitaplardan", "Kitap", "en-GB"))
		self.assertFalse(search_text_matches("kitaplardan", "Kitapevi"))

	def test_optional_accents(self):
		self.assertFalse(search_text_matches("cafe", "Café"))
		self.assertTrue(search_text_matches("cafe", "Café", ignore_accents=True))

	def test_turkish_i(self):
		self.assertFalse(search_text_matches("\u0131l\u0131k", "ilik", ignore_accents=True))

	def test_site_synonyms(self):
		with patch.object(frappe, "conf", {"search_synonyms": {"araba": ["otomobil"]}}):
			self.assertTrue(search_text_matches("araba", "Otomobil"))
			self.assertTrue(search_text_matches("otomobil", "Araba"))
		with patch.object(frappe, "conf", {}):
			self.assertFalse(search_text_matches("araba", "Otomobil"))

	def test_segmenter_receives_base_language(self):
		class Segmenter:
			def segment(self, text, language):
				return (language, text)

		analyzer = DefaultSearchAnalyzer(segmenter=Segmenter())
		for tag, word in (("ja-JP", "東京"), ("zh-Hans", "北京"), ("th-TH", "ไทย")):
			with self.subTest(tag=tag):
				self.assertEqual(analyzer.analyze(word, tag), (frozenset({tag[:2]}), frozenset({word})))

	def test_phrase_order_and_custom_stemmer(self):
		class Stemmer:
			def stem(self, word):
				return word.removesuffix("imiz")

		analyzer = DefaultSearchAnalyzer(stemmer=Stemmer())
		self.assertTrue(search_text_matches("yeni evimiz", "Yeni Ev", analyzer=analyzer))
		self.assertFalse(search_text_matches("yeni evimiz", "Ev Yeni", analyzer=analyzer))
