# SPDX-License-Identifier: MIT
"""Turkish date text is read in day, month, year order and checked against the calendar (CC-160).

The tests call the shell module's public API, as other platform_core modules do.
Each case has its own input, so one example cannot affect the other.
"""

import unittest
from datetime import date

from platform_core.shell.api import parse_locale_date


class TurkishDateTest(unittest.TestCase):
	def test_cc_160_a_leap_day_is_accepted(self):
		day = parse_locale_date("29.02.2028", "tr-TR")
		self.assertEqual(day, date(2028, 2, 29))

	def test_cc_160_b_missing_leap_day_does_not_roll_over(self):
		with self.assertRaises(ValueError):
			parse_locale_date("29.02.2027", "tr-TR")

	def test_day_comes_before_month(self):
		cases = {
			"03.04.2026": date(2026, 4, 3),
			"3.4.2026": date(2026, 4, 3),
			"31.12.2026": date(2026, 12, 31),
			" 01.01.2000 ": date(2000, 1, 1),
		}
		for raw, expected in cases.items():
			with self.subTest(raw=raw):
				self.assertEqual(parse_locale_date(raw, "tr"), expected)

	def test_real_days_of_each_month_are_checked(self):
		for raw in ("31.04.2026", "32.01.2026", "00.01.2026", "01.13.2026", "01.00.2026", "29.02.2100"):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				parse_locale_date(raw, "tr")
		self.assertEqual(parse_locale_date("29.02.2000", "tr"), date(2000, 2, 29))

	def test_other_shapes_are_rejected(self):
		for raw in (
			"2028-02-29",
			"02/29/2028",
			"29/02/2028",
			"29.02.28",
			"29.02",
			"",
			"abc",
			"٢٩.٠٢.٢٠٢٨",
			None,
			29,
		):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				parse_locale_date(raw, "tr")

	def test_language_without_rule_is_rejected(self):
		with self.assertRaises(ValueError):
			parse_locale_date("29.02.2028", "xx")


if __name__ == "__main__":
	unittest.main()
