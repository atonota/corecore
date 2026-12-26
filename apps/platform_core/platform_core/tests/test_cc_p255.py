# SPDX-License-Identifier: MIT
"""Language-sensitive sorting at the SDK and list boundaries."""

from unittest import TestCase
from unittest.mock import Mock, patch

from platform_core.shell import collection, session_locale


class TestLocaleOrder(TestCase):
	def test_alphabets(self):
		for tag, expected in (
			("tr-TR", ["\u0131l\u0131k", "ilk"]),
			("az-Latn-AZ", ["e", "ə", "f", "x", "\u0131", "i", "q", "l"]),
			("de", ["Äpfel", "Berlin", "Straße", "Strom"]),
			("sv", ["z", "å", "ä", "ö"]),
			("en", ["a", "z", "ö"]),
		):
			with self.subTest(tag=tag):
				key = session_locale.collation_key
				self.assertEqual(sorted(reversed(expected), key=lambda word: key(word, tag)), expected)

	def test_language_case(self):
		self.assertEqual(session_locale.upper("istanbul", "tr-TR"), "İSTANBUL")
		self.assertEqual(session_locale.lower("ΟΔΟΣ", "el"), "οδος")
		self.assertEqual(session_locale.lower("II\u0307", "az"), "\u0131i")

	def test_list_sorts_only_the_requested_page(self):
		masker = Mock()
		masker.name_exposes_masked_view_field.return_value = False
		masker.should_mask_in_view.return_value = False
		masker.mask_row_for_view.side_effect = lambda _dt, row, *_args, **_kwargs: row
		with (
			patch.object(collection, "frappe") as api,
			patch.object(collection, "check_readable"),
			patch("platform_core.shell.list_export.list_rules_cover_record_rules", return_value=True),
			patch.object(session_locale, "frappe", api),
		):
			meta = api.get_meta.return_value
			meta.issingle = meta.is_virtual = meta.istable = False
			meta.get_field.return_value.fieldtype = "Data"
			api.db.get_value.return_value = "tr-TR"
			for direction, expected in (("asc", ["2", "1", "3"]), ("desc", ["3", "1", "2"])):
				api.get_list.return_value = [
					{"name": "1", "title": "Çağla"},
					{"name": "2", "title": "Cem"},
					{"name": "3", "title": "Deniz"},
				]
				query = collection.ListQuery(doctype="Note", order_by=f"title {direction}", limit_start=20)
				rows = collection.read_list(query, "reader", masker)
				self.assertEqual(rows, [{"name": name} for name in expected])
				request = api.get_list.call_args.kwargs
				self.assertIn("title", request["fields"])
				self.assertEqual((request["limit_start"], request["limit_page_length"]), (20, 20))
