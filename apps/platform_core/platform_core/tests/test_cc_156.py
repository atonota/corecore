# SPDX-License-Identifier: MIT
"""Turkish lira is shown in the Turkish format (CC-156).

Expected behaviour comes from task CC-156:

- CC-156-A: 1250.05 TRY is shown as "₺1.250,05". The minor unit always has two digits.
- CC-156-B: an unknown currency code is refused. The amount is never taken as lira.

The amount and the currency code are passed separately. The tests call the shell module's
public API, as other platform_core modules do. Each case builds its own cc-156 arena with its
own amount and code, so one example cannot affect the other.
"""

import importlib.util
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
REAL_BABEL = "babel" in sys.modules or importlib.util.find_spec("babel") is not None


class CC156Arena:
	"""One isolated cc-156 arena: its own amount, currency code and formatter."""

	def __init__(self, case: str, amount, currency_code):
		self.case = case
		self.amount = amount
		self.currency_code = currency_code

	def show(self, language_tag: str = "tr-TR") -> str:
		from platform_core.shell.api import format_locale_money

		return format_locale_money(self.amount, self.currency_code, language_tag)


class ShellMoneyCase(unittest.TestCase):
	"""Gives every case the shell API. Without a bench only the framework boundary is stood in."""

	def setUp(self):
		if not REAL_BABEL:
			from platform_core.tests.test_cc_p262 import _build_babel_stand_in

			self.enterContext(patch.dict(sys.modules, _build_babel_stand_in()))
		if REAL_FRAPPE:
			return
		frappe_stand_in = types.ModuleType("frappe")
		frappe_stand_in._ = lambda text, *args, **kwargs: text
		frappe_stand_in.ValidationError = type("ValidationError", (Exception,), {})
		frappe_utils = types.ModuleType("frappe.utils")
		frappe_utils.get_system_timezone = lambda: "Europe/Istanbul"
		frappe_stand_in.utils = frappe_utils
		self.enterContext(patch.dict(sys.modules, {"frappe": frappe_stand_in, "frappe.utils": frappe_utils}))
		# The locale modules load again on the stand-in. The real modules come back after the case.
		self.enterContext(patch.dict(sys.modules))
		for loaded in ("platform_core.shell.session_locale", "platform_core.market_gate"):
			sys.modules.pop(loaded, None)
		# Without a bench the shell API cannot load the desk bootstrap. The real formatter
		# stands in its place, behind the same public name.
		from platform_core.shell import session_locale

		shell_api = types.ModuleType("platform_core.shell.api")
		shell_api.format_locale_money = session_locale.format_locale_money
		self.enterContext(patch.dict(sys.modules, {"platform_core.shell.api": shell_api}))


class TestCC156TurkishLira(ShellMoneyCase):
	def test_cc_156_a_kurus_has_two_digits(self):
		arena = CC156Arena("A", Decimal("1250.05"), "TRY")
		self.assertEqual(arena.show(), "₺1.250,05")
		self.assertEqual(CC156Arena("A-half", Decimal("1250.5"), "TRY").show(), "₺1.250,50")
		self.assertEqual(CC156Arena("A-whole", 1250, "TRY").show(), "₺1.250,00")

	def test_cc_156_b_unknown_currency_is_not_lira(self):
		for code in ("XYZ", "", None, "TL", "try ", 949):
			arena = CC156Arena(f"B-{code}", Decimal("1250.05"), code)
			with self.subTest(code=code), self.assertRaises(ValueError):
				arena.show()

	def test_known_currencies_keep_their_own_sign(self):
		cases = {"EUR": "€1.250,05", "GBP": "£1.250,05", "TRY": "₺1.250,05"}
		for code, expected in cases.items():
			with self.subTest(code=code):
				self.assertEqual(CC156Arena(code, Decimal("1250.05"), code).show(), expected)

	def test_grouping_and_sign(self):
		cases = {
			Decimal("0.05"): "₺0,05",
			Decimal("999.99"): "₺999,99",
			Decimal("1234567.89"): "₺1.234.567,89",
			Decimal("-1250.05"): "-₺1.250,05",
		}
		for amount, expected in cases.items():
			with self.subTest(amount=amount):
				self.assertEqual(CC156Arena(str(amount), amount, "TRY").show(), expected)

	def test_amount_is_never_rounded_or_guessed(self):
		for amount in (
			Decimal("1250.055"),
			1250.05,
			"1250,05",
			True,
			None,
			Decimal("NaN"),
			Decimal("Infinity"),
		):
			with self.subTest(amount=amount), self.assertRaises(ValueError):
				CC156Arena("guess", amount, "TRY").show()

	def test_language_without_rule_is_rejected(self):
		with self.assertRaises(ValueError):
			CC156Arena("lang", Decimal("1250.05"), "TRY").show("xx")


if __name__ == "__main__":
	unittest.main()
