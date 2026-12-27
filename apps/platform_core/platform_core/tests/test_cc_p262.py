# SPDX-License-Identifier: MIT
"""CC-P262: ISO 4217 currency minor units, CLDR number formatting, -u-nu digits and cash rounding.

Expected behaviour comes from task CC-P262:

- ISO 4217 minor-unit digits live in a JSON table under `contracts/` (`JPY`: 0, `TRY`: 2, `KWD`: 3).
- `format_locale_money` reads minor-unit digits from that table and number formatting from CLDR.
- Cash rounding is a separate function (`round_cash_amount`). `format_locale_money` never rounds.
- The numbering system is chosen from the `-u-nu` extension of the BCP 47 language tag.
- CC-P262-A: 1500 JPY formatted in `ja-JP` has no decimal places.
- CC-P262-B: 1.234 KWD shows three decimal places.
- CC-P262-C: 1234567.89 formatted in `en-IN` shows the `"12,34,567.89"` grouping.
- CC-P262-D: 10.03 CHF rounded with the cash rule becomes `10.05`.
"""

import importlib.util
import json
import sys
import types
import unittest
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[2]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
REAL_BABEL = "babel" in sys.modules or importlib.util.find_spec("babel") is not None


def _contract_currencies_path() -> Path:
	for candidate in (
		ROOT / "contracts" / "currencies.json",
		PACKAGE.parent / "contracts" / "currencies.json",
	):
		if candidate.is_file():
			return candidate
	return ROOT / "contracts" / "currencies.json"


@dataclass(frozen=True)
class _StandInPattern:
	grouping: tuple[int, int]
	prefix: tuple[str, str] = ("", "-")
	suffix: tuple[str, str] = ("", "")


class _StandInUnknownLocaleError(Exception):
	pass


@dataclass(frozen=True)
class _StandInLocale:
	code: str
	territory: str | None
	default_numbering_system: str
	number_symbols: dict[str, dict[str, str]]
	decimal_formats: dict[None, _StandInPattern]
	currency_formats: dict[str, _StandInPattern]
	territories: dict[str, str]


_STAND_IN_SYSTEMS = (
	"arab",
	"arabext",
	"beng",
	"deva",
	"fullwide",
	"hanidec",
	"latn",
	"thai",
)

_STAND_IN_LOCALES = {
	"tr": ("TR", "latn", ".", ",", (3, 3), ("¤", "-¤"), ("", "")),
	"tr_TR": ("TR", "latn", ".", ",", (3, 3), ("¤", "-¤"), ("", "")),
	"ja": ("JP", "latn", ",", ".", (3, 3), ("¤", "-¤"), ("", "")),
	"ja_JP": ("JP", "latn", ",", ".", (3, 3), ("¤", "-¤"), ("", "")),
	"en": ("US", "latn", ",", ".", (3, 3), ("¤", "-¤"), ("", "")),
	"en_GB": ("GB", "latn", ",", ".", (3, 3), ("¤", "-¤"), ("", "")),
	"en_US": ("US", "latn", ",", ".", (3, 3), ("¤", "-¤"), ("", "")),
	"en_IN": ("IN", "latn", ",", ".", (3, 2), ("¤", "-¤"), ("", "")),
	"ar": ("EG", "arab", ",", ".", (3, 3), ("\u200f", "\u200f-"), ("\xa0¤", "\xa0¤")),
	"ar_EG": ("EG", "arab", ",", ".", (3, 3), ("\u200f", "\u200f-"), ("\xa0¤", "\xa0¤")),
	"ar_KW": ("KW", "arab", ",", ".", (3, 3), ("\u200f", "\u200f-"), ("\xa0¤", "\xa0¤")),
	"fa_IR": ("IR", "arabext", ",", ".", (3, 3), ("\u200e¤\xa0", "\u200e-¤\xa0"), ("", "")),
	"de_CH": ("CH", "latn", "\u2019", ".", (3, 3), ("¤\xa0", "¤-"), ("", "")),
}

_STAND_IN_CURRENCY_SYMBOLS = {
	("TRY", "tr"): "₺",
	("TRY", "tr_TR"): "₺",
	("EUR", "tr"): "€",
	("EUR", "tr_TR"): "€",
	("EUR", "en_GB"): "€",
	("GBP", "tr"): "£",
	("GBP", "tr_TR"): "£",
	("GBP", "en_GB"): "£",
	("JPY", "ja"): "￥",
	("JPY", "ja_JP"): "￥",
	("INR", "en_IN"): "₹",
	("USD", "en_IN"): "$",
	("USD", "en_US"): "$",
}

_STAND_IN_TERRITORIES = {
	"CH": "Switzerland",
	"DE": "Germany",
	"EG": "Egypt",
	"GB": "United Kingdom",
	"IN": "India",
	"IR": "Iran",
	"JP": "Japan",
	"KW": "Kuwait",
	"TR": "Turkiye",
	"US": "United States",
}


def _build_babel_stand_in() -> dict[str, types.ModuleType]:
	"""Stand in Babel's CLDR boundary only when no Frappe 16 bench environment is active."""

	def parse_locale(identifier, sep="_"):
		normalized = str(identifier).replace(sep, "_")
		spec = _STAND_IN_LOCALES.get(normalized)
		if spec is None:
			raise _StandInUnknownLocaleError(f"unknown locale {identifier!r}")
		territory, default_ns, group_mark, decimal_mark, grouping, prefix, suffix = spec
		symbols = {
			system_code: {
				"group": "\u066c" if system_code in {"arab", "arabext"} else group_mark,
				"decimal": "\u066b" if system_code in {"arab", "arabext"} else decimal_mark,
				"minusSign": "-",
			}
			for system_code in _STAND_IN_SYSTEMS
		}
		return _StandInLocale(
			code=normalized,
			territory=territory,
			default_numbering_system=default_ns,
			number_symbols=symbols,
			decimal_formats={None: _StandInPattern(grouping=grouping)},
			currency_formats={"standard": _StandInPattern(grouping=grouping, prefix=prefix, suffix=suffix)},
			territories=dict(_STAND_IN_TERRITORIES),
		)

	def get_decimal_symbol(locale, *, numbering_system="latn"):
		chosen = locale.default_numbering_system if numbering_system == "default" else numbering_system
		return locale.number_symbols[chosen]["decimal"]

	def get_group_symbol(locale, *, numbering_system="latn"):
		chosen = locale.default_numbering_system if numbering_system == "default" else numbering_system
		return locale.number_symbols[chosen]["group"]

	def get_currency_symbol(currency, locale):
		loc_obj = parse_locale(locale) if isinstance(locale, str) else locale
		return _STAND_IN_CURRENCY_SYMBOLS.get((currency, loc_obj.code), currency)

	babel_mod = types.ModuleType("babel")
	babel_core = types.ModuleType("babel.core")
	babel_core.Locale = types.SimpleNamespace(parse=parse_locale)
	babel_core.UnknownLocaleError = _StandInUnknownLocaleError
	babel_numbers = types.ModuleType("babel.numbers")
	babel_numbers.get_decimal_symbol = get_decimal_symbol
	babel_numbers.get_group_symbol = get_group_symbol
	babel_numbers.get_currency_symbol = get_currency_symbol
	babel_mod.core = babel_core
	babel_mod.numbers = babel_numbers
	return {
		"babel": babel_mod,
		"babel.core": babel_core,
		"babel.numbers": babel_numbers,
	}


class CCP262Arena:
	"""Isolated cc-p262 arena that exercises the public shell formatting boundary."""

	def format_money(self, amount, currency_code, language_tag: str = "tr-TR") -> str:
		from platform_core.shell.api import format_locale_money

		return format_locale_money(amount, currency_code, language_tag)

	def format_number(self, amount, language_tag: str = "tr-TR") -> str:
		from platform_core.shell.api import format_locale_number

		return format_locale_number(amount, language_tag)

	def parse_number(self, raw_text, language_tag: str = "tr-TR") -> Decimal:
		from platform_core.shell.api import parse_locale_number

		return parse_locale_number(raw_text, language_tag)

	def round_cash(self, amount, currency_code) -> Decimal:
		from platform_core.shell.api import round_cash_amount

		return round_cash_amount(amount, currency_code)


class ShellCCP262Case(unittest.TestCase):
	"""Provide the public shell API, standing in only missing framework packages off-bench."""

	def setUp(self):
		if not REAL_BABEL:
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
		self.enterContext(patch.dict(sys.modules))
		for loaded in ("platform_core.shell.session_locale", "platform_core.market_gate"):
			sys.modules.pop(loaded, None)
		from platform_core.shell import session_locale

		shell_api = types.ModuleType("platform_core.shell.api")
		for exported_name in (
			"CashRounder",
			"CurrencyTable",
			"LocaleMoneyFormatter",
			"LocaleNumberFormatter",
			"format_locale_money",
			"format_locale_number",
			"parse_locale_number",
			"round_cash_amount",
		):
			if hasattr(session_locale, exported_name):
				setattr(shell_api, exported_name, getattr(session_locale, exported_name))
		self.enterContext(patch.dict(sys.modules, {"platform_core.shell.api": shell_api}))


class TestCCP262CurrencyAndNumberFormatting(ShellCCP262Case):
	def test_cc_p262_a_jpy_in_japanese_has_no_decimal_places(self):
		arena = CCP262Arena()
		formatted_int = arena.format_money(1500, "JPY", "ja-JP")
		formatted_decimal = arena.format_money(Decimal("1500"), "JPY", "ja-JP")
		self.assertEqual(formatted_int, "￥1,500")
		self.assertEqual(formatted_decimal, "￥1,500")
		self.assertNotIn(".", formatted_int)
		with self.assertRaises(ValueError):
			arena.format_money(Decimal("1500.5"), "JPY", "ja-JP")

	def test_cc_p262_b_kwd_shows_three_decimal_places(self):
		arena = CCP262Arena()
		self.assertEqual(arena.format_money(Decimal("1.234"), "KWD"), "KWD1,234")
		self.assertEqual(arena.format_money(Decimal("1.234"), "KWD", "en-GB"), "KWD1.234")
		self.assertEqual(arena.format_money(Decimal("1.2"), "KWD", "en-GB"), "KWD1.200")
		with self.assertRaises(ValueError):
			arena.format_money(Decimal("1.2345"), "KWD", "en-GB")

	def test_cc_p262_c_indian_english_shows_lakh_grouping(self):
		arena = CCP262Arena()
		self.assertEqual(arena.format_number(Decimal("1234567.89"), "en-IN"), "12,34,567.89")
		self.assertEqual(arena.format_money(Decimal("1234567.89"), "INR", "en-IN"), "₹12,34,567.89")
		self.assertEqual(arena.parse_number("12,34,567.89", "en-IN"), Decimal("1234567.89"))

	def test_cc_p262_d_chf_cash_rounding_is_separate_and_rounds_to_five_rappen(self):
		arena = CCP262Arena()
		self.assertEqual(arena.round_cash(Decimal("10.03"), "CHF"), Decimal("10.05"))
		self.assertEqual(arena.round_cash(Decimal("10.02"), "CHF"), Decimal("10.00"))
		self.assertEqual(arena.round_cash(Decimal("10.025"), "CHF"), Decimal("10.05"))
		self.assertEqual(arena.round_cash(Decimal("10.07"), "CHF"), Decimal("10.05"))
		self.assertEqual(arena.round_cash(Decimal("10.08"), "CHF"), Decimal("10.10"))
		self.assertEqual(arena.round_cash(Decimal("-10.03"), "CHF"), Decimal("-10.05"))
		# format_locale_money never applies cash rounding on its own.
		self.assertEqual(arena.format_money(Decimal("10.03"), "CHF", "de-CH"), "CHF\xa010.03")
		with self.assertRaises(ValueError):
			arena.format_money(Decimal("10.035"), "CHF", "de-CH")

	def test_numbering_system_is_selected_from_u_nu_extension(self):
		arena = CCP262Arena()
		# Eastern Arabic digits (U+0660..U+0669) with Arabic group (U+066C) and decimal (U+066B) marks.
		self.assertEqual(
			arena.format_money(Decimal("1250.05"), "TRY", "tr-TR-u-nu-arab"),
			"₺\u0661\u066c\u0662\u0665\u0660\u066b\u0660\u0665",
		)
		self.assertEqual(
			arena.format_number(Decimal("1234567.89"), "en-IN-u-nu-arab"),
			"\u0661\u0662\u066c\u0663\u0664\u066c\u0665\u0666\u0667\u066b\u0668\u0669",
		)
		# Extended Arabic-Indic digits (U+06F0..U+06F9).
		self.assertEqual(
			arena.format_number(Decimal("1500"), "fa-IR-u-nu-arabext"),
			"\u06f1\u066c\u06f5\u06f0\u06f0",
		)
		self.assertEqual(
			arena.format_number(Decimal("1234.56"), "ar-EG-u-nu-latn"),
			"1,234.56",
		)
		self.assertEqual(
			arena.format_money(Decimal("1250.05"), "GBP", "en-GB-u-ms-metric-nu-arab"),
			"£\u0661\u066c\u0662\u0665\u0660\u066b\u0660\u0665",
		)
		for bad_tag in ("tr-TR-u-nu", "tr-TR-u-nu-unknown", "tr-TR-u-nu-roman"):
			with self.subTest(bad_tag=bad_tag), self.assertRaises(ValueError):
				arena.format_money(Decimal("10.00"), "TRY", bad_tag)

	def test_unknown_currency_and_unknown_language_are_rejected(self):
		arena = CCP262Arena()
		for bad_currency in ("XYZ", "XXX", "XAU", "TL", "try", "try ", "", None, 949):
			with self.subTest(bad_currency=bad_currency):
				with self.assertRaises(ValueError):
					arena.format_money(Decimal("10"), bad_currency, "tr-TR")
				with self.assertRaises(ValueError):
					arena.round_cash(Decimal("10"), bad_currency)
		for bad_language in ("xx", "zz-ZZ", "en-ZZ", "und", "root", "", None):
			with self.subTest(bad_language=bad_language):
				with self.assertRaises(ValueError):
					arena.format_money(Decimal("10.00"), "TRY", bad_language)
				with self.assertRaises(ValueError):
					arena.format_number(Decimal("10.00"), bad_language)

	def test_iso_4217_contract_table_matches_app_copy(self):
		from platform_core.shell import session_locale

		contract_path = _contract_currencies_path()
		self.assertTrue(contract_path.is_file(), f"{contract_path} is missing")
		contract_doc = json.loads(contract_path.read_text(encoding="utf-8"))
		minor_units = contract_doc["minor_units"]
		self.assertEqual(minor_units["JPY"], 0)
		self.assertEqual(minor_units["TRY"], 2)
		self.assertEqual(minor_units["KWD"], 3)
		self.assertEqual(contract_doc["cash_increments"]["CHF"], "0.05")
		app_table = session_locale.currency_table()
		self.assertEqual(app_table.minor_units_map(), minor_units)
		self.assertEqual(
			app_table.cash_increments_map(),
			{code: Decimal(step) for code, step in contract_doc["cash_increments"].items()},
		)

	def test_oop_services_take_dependencies_through_constructors(self):
		from platform_core.shell import session_locale

		custom_table = session_locale.CurrencyTable(
			minor_units={"CHF": 2, "JPY": 0, "KWD": 3},
			cash_increments={"CHF": Decimal("0.05")},
		)
		rounder = session_locale.CashRounder(currency_table=custom_table)
		self.assertEqual(rounder.round_amount(Decimal("10.03"), "CHF"), Decimal("10.05"))
		formatter = session_locale.LocaleMoneyFormatter(currency_table=custom_table)
		self.assertEqual(formatter.format_money(1500, "JPY", "ja-JP"), "￥1,500")
		with self.assertRaises(ValueError):
			formatter.format_money(Decimal("10.00"), "TRY", "tr-TR")


if __name__ == "__main__":
	unittest.main()
