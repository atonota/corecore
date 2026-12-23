# SPDX-License-Identifier: MIT
"""Turkish number text is read as an exact decimal (CC-155).

The tests call the shell module's public API, as other platform_core modules do.
Each case has its own input, so one example cannot affect the other.
"""

import unittest
from decimal import Decimal

from platform_core.shell.api import parse_locale_number


class TurkishNumberTest(unittest.TestCase):
	def test_cc_155_a_grouped_value_becomes_exact_decimal(self):
		amount = parse_locale_number("1.234,50", "tr-TR")
		self.assertIsInstance(amount, Decimal)
		self.assertEqual(amount, Decimal("1234.50"))
		self.assertEqual(str(amount), "1234.50")

	def test_cc_155_b_ambiguous_text_is_rejected(self):
		with self.assertRaises(ValueError):
			parse_locale_number("1,2,3", "tr-TR")

	def test_decimal_and_group_marks_stay_separate(self):
		cases = {
			"1.234": Decimal("1234"),
			"0,5": Decimal("0.5"),
			"-1.234.567,89": Decimal("-1234567.89"),
			" 12 ": Decimal("12"),
		}
		for raw, expected in cases.items():
			with self.subTest(raw=raw):
				self.assertEqual(parse_locale_number(raw, "tr"), expected)

	def test_misplaced_marks_are_rejected(self):
		for raw in ("1.5", "1,234.50", "1.23,4.5", ",5", "1,", "12.34", "", "abc", "1 234", "١٢٣", None, 12):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				parse_locale_number(raw, "tr")

	def test_language_without_rule_is_rejected(self):
		with self.assertRaises(ValueError):
			parse_locale_number("1.234,50", "xx")


if __name__ == "__main__":
	unittest.main()
