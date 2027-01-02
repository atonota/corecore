# SPDX-License-Identifier: MIT
"""CLDR number, currency, cash rounding, money and calendar date formatting and parsing (CC-155, CC-156, CC-160, CC-P262)."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Protocol

from platform_core.locale_chain import parse_language_tag

# Copy of `contracts/currencies.json` for ISO 4217 minor units and cash rounding (CC-P262).
CURRENCIES_FILE = Path(__file__).resolve().parents[1] / "config" / "currencies.json"
CURRENCY = re.compile(r"^[A-Z]{3}$")
MAX_CURRENCY_MINOR_UNITS = 4
UNDETERMINED_LANGUAGES = frozenset({"und", "root", "mul", "zxx", "mis"})
BCP47_VARIANT = re.compile(r"^(?:[0-9][0-9a-z]{3}|[0-9a-z]{5,8})$")
BCP47_SUBTAG = re.compile(r"^[0-9a-z]{1,8}$")
ASCII_DIGITS = "0123456789"
_CLDR_DIGIT_ZERO_CODEPOINTS = {
	"adlm": 0x1E950,
	"ahom": 0x11730,
	"arab": 0x0660,
	"arabext": 0x06F0,
	"bali": 0x1B50,
	"beng": 0x09E6,
	"bhks": 0x11C50,
	"brah": 0x11066,
	"cakm": 0x11136,
	"cham": 0xAA50,
	"deva": 0x0966,
	"diak": 0x11950,
	"fullwide": 0xFF10,
	"gara": 0x10D40,
	"gong": 0x11DA0,
	"gonm": 0x11D50,
	"gujr": 0x0AE6,
	"gukh": 0x16130,
	"guru": 0x0A66,
	"hmng": 0x16B50,
	"hmnp": 0x1E140,
	"java": 0xA9D0,
	"kali": 0xA900,
	"kawi": 0x11F50,
	"khmr": 0x17E0,
	"knda": 0x0CE6,
	"krai": 0x16D70,
	"lana": 0x1A80,
	"lanatham": 0x1A90,
	"laoo": 0x0ED0,
	"latn": 0x0030,
	"lepc": 0x1C40,
	"limb": 0x1946,
	"mathbold": 0x1D7CE,
	"mathdbl": 0x1D7D8,
	"mathmono": 0x1D7F6,
	"mathsanb": 0x1D7EC,
	"mathsans": 0x1D7E2,
	"mlym": 0x0D66,
	"modi": 0x11650,
	"mong": 0x1810,
	"mroo": 0x16A60,
	"mtei": 0xABF0,
	"mymr": 0x1040,
	"mymrepka": 0x116DA,
	"mymrpao": 0x116D0,
	"mymrshan": 0x1090,
	"mymrtlng": 0xA9F0,
	"nagm": 0x1E4F0,
	"newa": 0x11450,
	"nkoo": 0x07C0,
	"olck": 0x1C50,
	"onao": 0x1E5F1,
	"orya": 0x0B66,
	"osma": 0x104A0,
	"outlined": 0x1CCF0,
	"rohg": 0x10D30,
	"saur": 0xA8D0,
	"segment": 0x1FBF0,
	"shrd": 0x111D0,
	"sind": 0x112F0,
	"sinh": 0x0DE6,
	"sora": 0x110F0,
	"sund": 0x1BB0,
	"sunu": 0x11BF0,
	"takr": 0x116C0,
	"talu": 0x19D0,
	"tamldec": 0x0BE6,
	"telu": 0x0C66,
	"thai": 0x0E50,
	"tibt": 0x0F20,
	"tirh": 0x114D0,
	"tnsa": 0x16AC0,
	"vaii": 0xA620,
	"wara": 0x118E0,
	"wcho": 0x1E2F0,
}
def _build_cldr_numbering_digits() -> dict[str, str]:
	digits_by_system = {
		system_code: "".join(chr(zero_point + offset) for offset in range(10))
		for system_code, zero_point in _CLDR_DIGIT_ZERO_CODEPOINTS.items()
	}
	digits_by_system["hanidec"] = "〇一二三四五六七八九"
	return digits_by_system


CLDR_NUMBERING_DIGITS: dict[str, str] = _build_cldr_numbering_digits()
# Order of day, month and year in a written date, and the mark between them (CC-160).
DATE_FORMATS = {"tr": ("dmy", ".")}


@dataclass(frozen=True, slots=True)
class ParsedFormattingLocaleTag:
	"""Normalized BCP 47 base tag and optional `-u-nu` numbering system extension (CC-P262)."""

	base_tag: str
	language: str
	region: str | None
	numbering_system: str | None


@dataclass(frozen=True, slots=True)
class CldrLocaleFormat:
	"""Resolved CLDR number and currency format rules for one locale and numbering system (CC-P262)."""

	locale_tag: str
	numbering_system: str
	digits: str
	decimal_mark: str
	group_mark: str
	decimal_grouping: tuple[int, int]
	decimal_prefix: tuple[str, str]
	decimal_suffix: tuple[str, str]
	currency_grouping: tuple[int, int]
	currency_prefix: tuple[str, str]
	currency_suffix: tuple[str, str]


class CldrFormatProvider(Protocol):
	"""Service that supplies CLDR number patterns, symbols and currency signs."""

	def resolve(self, language_tag: str) -> CldrLocaleFormat: ...

	def currency_symbol(self, currency_code: str, locale_tag: str) -> str: ...


def parse_formatting_locale_tag(raw_tag: object) -> ParsedFormattingLocaleTag | None:
	"""Parse a BCP 47 tag with optional `-u-` extensions, extracting `-u-nu` when present."""
	if not isinstance(raw_tag, str) or not raw_tag.strip():
		return None
	raw_parts = raw_tag.strip().replace("_", "-").split("-")
	if any(
		not subtag or not subtag.isascii() or not BCP47_SUBTAG.fullmatch(subtag.lower())
		for subtag in raw_parts
	):
		return None
	language = raw_parts[0].lower()
	if not re.fullmatch(r"[a-z]{2,3}", language) or language in UNDETERMINED_LANGUAGES:
		return None
	cursor = 1
	base_parts = [language]
	if cursor < len(raw_parts) and len(raw_parts[cursor]) == 4 and raw_parts[cursor].isalpha():
		base_parts.append(raw_parts[cursor].title())
		cursor += 1
	region: str | None = None
	if cursor < len(raw_parts) and (
		(len(raw_parts[cursor]) == 2 and raw_parts[cursor].isalpha())
		or (len(raw_parts[cursor]) == 3 and raw_parts[cursor].isdigit())
	):
		region_subtag = raw_parts[cursor].upper()
		base_parts.append(region_subtag)
		if region_subtag.isalpha():
			region = region_subtag
		cursor += 1
	while cursor < len(raw_parts) and BCP47_VARIANT.fullmatch(raw_parts[cursor].lower()):
		cursor += 1
	numbering_system: str | None = None
	seen_singletons: set[str] = set()
	while cursor < len(raw_parts):
		singleton = raw_parts[cursor].lower()
		if len(singleton) != 1 or singleton in seen_singletons:
			return None
		seen_singletons.add(singleton)
		cursor += 1
		if singleton == "x":
			if cursor >= len(raw_parts):
				return None
			cursor = len(raw_parts)
			break
		extension_subtags: list[str] = []
		while cursor < len(raw_parts) and len(raw_parts[cursor]) >= 2:
			extension_subtags.append(raw_parts[cursor].lower())
			cursor += 1
		if not extension_subtags:
			return None
		if singleton == "u":
			ext_index = 0
			while ext_index < len(extension_subtags) and len(extension_subtags[ext_index]) >= 3:
				ext_index += 1
			seen_keys: set[str] = set()
			while ext_index < len(extension_subtags):
				ext_key = extension_subtags[ext_index]
				if len(ext_key) != 2 or ext_key in seen_keys:
					return None
				seen_keys.add(ext_key)
				ext_index += 1
				type_parts: list[str] = []
				while ext_index < len(extension_subtags) and len(extension_subtags[ext_index]) >= 3:
					type_parts.append(extension_subtags[ext_index])
					ext_index += 1
				if ext_key == "nu":
					if len(type_parts) != 1 or type_parts[0] not in CLDR_NUMBERING_DIGITS:
						return None
					numbering_system = type_parts[0]
	return ParsedFormattingLocaleTag(
		base_tag="-".join(base_parts),
		language=language,
		region=region,
		numbering_system=numbering_system,
	)


class BabelCldrFormatProvider:
	"""Read CLDR number patterns, symbols and currency signs from Babel (CC-P262)."""

	def resolve(self, language_tag: str) -> CldrLocaleFormat:
		parsed_tag = parse_formatting_locale_tag(language_tag)
		if parsed_tag is None:
			raise ValueError("No number format for this language.")
		from babel.core import Locale, UnknownLocaleError
		from babel.numbers import get_decimal_symbol, get_group_symbol

		try:
			locale = Locale.parse(parsed_tag.base_tag, sep="-")
		except (UnknownLocaleError, ValueError) as error:
			raise ValueError("No number format for this language.") from error
		if parsed_tag.region and (parsed_tag.region == "ZZ" or parsed_tag.region not in locale.territories):
			raise ValueError("No number format for this language.")
		active_system = parsed_tag.numbering_system or locale.default_numbering_system or "latn"
		digits = CLDR_NUMBERING_DIGITS.get(active_system)
		if digits is None or active_system not in locale.number_symbols:
			raise ValueError("Unsupported numbering system.")
		decimal_pattern = locale.decimal_formats.get(None)
		currency_pattern = locale.currency_formats.get("standard")
		if decimal_pattern is None or currency_pattern is None:
			raise ValueError("No number format for this language.")
		return CldrLocaleFormat(
			locale_tag=parsed_tag.base_tag,
			numbering_system=active_system,
			digits=digits,
			decimal_mark=get_decimal_symbol(locale, numbering_system=active_system),
			group_mark=get_group_symbol(locale, numbering_system=active_system),
			decimal_grouping=tuple(decimal_pattern.grouping),
			decimal_prefix=tuple(decimal_pattern.prefix),
			decimal_suffix=tuple(decimal_pattern.suffix),
			currency_grouping=tuple(currency_pattern.grouping),
			currency_prefix=tuple(currency_pattern.prefix),
			currency_suffix=tuple(currency_pattern.suffix),
		)

	def currency_symbol(self, currency_code: str, locale_tag: str) -> str:
		from babel.core import Locale
		from babel.numbers import get_currency_symbol

		locale = Locale.parse(locale_tag, sep="-")
		return get_currency_symbol(currency_code, locale=locale)


class CurrencyTable:
	"""ISO 4217 currency minor-unit digits and cash rounding increments (CC-P262)."""

	def __init__(
		self,
		minor_units: Mapping[str, int] | None = None,
		cash_increments: Mapping[str, Decimal | str] | None = None,
	) -> None:
		if minor_units is None and cash_increments is None:
			loaded_units, loaded_increments = _read_currencies_file()
		else:
			if not isinstance(minor_units, Mapping):
				raise TypeError("CurrencyTable minor_units must be a mapping.")
			loaded_units = dict(minor_units)
			loaded_increments = dict(cash_increments or {})
		validated_units: dict[str, int] = {}
		for code, minor_digits in loaded_units.items():
			if not isinstance(code, str) or not CURRENCY.fullmatch(code):
				raise ValueError("Each currency code must be three capital ASCII letters.")
			if type(minor_digits) is not int or not (0 <= minor_digits <= MAX_CURRENCY_MINOR_UNITS):
				raise ValueError("Each minor-unit count must be an integer between 0 and 4.")
			validated_units[code] = minor_digits
		validated_increments: dict[str, Decimal] = {}
		for code, raw_step in loaded_increments.items():
			if code not in validated_units:
				raise ValueError("Cash rounding currency must exist in minor_units.")
			try:
				step = raw_step if isinstance(raw_step, Decimal) else Decimal(str(raw_step))
			except InvalidOperation as error:
				raise ValueError("Invalid cash rounding increment.") from error
			minor = Decimal(1).scaleb(-validated_units[code])
			if not step.is_finite() or step <= 0 or step.quantize(minor) != step:
				raise ValueError("Cash rounding increment must be a positive multiple of the minor unit.")
			validated_increments[code] = step
		self._minor_units = validated_units
		self._cash_increments = validated_increments

	def minor_units_for(self, currency_code: object) -> int:
		if not isinstance(currency_code, str) or currency_code not in self._minor_units:
			raise ValueError("The currency code is unknown.")
		return self._minor_units[currency_code]

	def cash_increment_for(self, currency_code: object) -> Decimal:
		minor_digits = self.minor_units_for(currency_code)
		return self._cash_increments.get(currency_code, Decimal(1).scaleb(-minor_digits))

	def minor_units_map(self) -> dict[str, int]:
		return dict(self._minor_units)

	def cash_increments_map(self) -> dict[str, Decimal]:
		return dict(self._cash_increments)


def _read_currencies_file() -> tuple[dict[str, int], dict[str, str]]:
	payload = json.loads(CURRENCIES_FILE.read_text(encoding="utf-8"))
	return dict(payload["minor_units"]), dict(payload.get("cash_increments", {}))


@cache
def currency_table() -> CurrencyTable:
	"""Cached ISO 4217 currency table copied from `contracts/currencies.json` (CC-P262)."""
	return CurrencyTable()


def _exact_decimal(amount: object) -> Decimal:
	if isinstance(amount, bool) or not isinstance(amount, Decimal | int):
		raise ValueError("The amount must be a Decimal or an integer.")
	exact = Decimal(amount)
	if not exact.is_finite():
		raise ValueError("The amount must be a finite number.")
	return exact


def _group_integer_digits(whole_digits: str, grouping: tuple[int, int], group_mark: str) -> str:
	primary, secondary = grouping[0], grouping[1]
	if primary <= 0 or primary >= 100 or len(whole_digits) <= primary:
		return whole_digits
	step = secondary if 0 < secondary < 100 else primary
	chunks = [whole_digits[-primary:]]
	remaining = whole_digits[:-primary]
	while len(remaining) > step:
		chunks.append(remaining[-step:])
		remaining = remaining[:-step]
	if remaining:
		chunks.append(remaining)
	return group_mark.join(reversed(chunks))


def _transliterate_digits(number_text: str, target_digits: str) -> str:
	if target_digits == ASCII_DIGITS:
		return number_text
	return number_text.translate(str.maketrans(ASCII_DIGITS, target_digits))


class CashRounder:
	"""Round cash amounts to the currency's physical cash increment using constructor services (CC-P262)."""

	def __init__(self, currency_table: CurrencyTable | None = None) -> None:
		if currency_table is not None and not isinstance(currency_table, CurrencyTable):
			raise TypeError("CashRounder currency_table must be a CurrencyTable.")
		self._currencies = globals()["currency_table"]() if currency_table is None else currency_table

	def round_amount(self, amount: object, currency_code: object) -> Decimal:
		minor_digits = self._currencies.minor_units_for(currency_code)
		step = self._currencies.cash_increment_for(currency_code)
		exact = _exact_decimal(amount)
		minor = Decimal(1).scaleb(-minor_digits)
		steps = (exact / step).quantize(Decimal(1), rounding=ROUND_HALF_UP)
		rounded = (steps * step).quantize(minor)
		return Decimal(0).quantize(minor) if rounded == 0 else rounded


class LocaleNumberFormatter:
	"""Format and parse locale numbers using a constructor-injected CLDR provider (CC-P262)."""

	def __init__(self, format_provider: CldrFormatProvider | None = None) -> None:
		if format_provider is not None and not callable(getattr(format_provider, "resolve", None)):
			raise TypeError("LocaleNumberFormatter needs a format_provider with a resolve() method.")
		self._provider = BabelCldrFormatProvider() if format_provider is None else format_provider

	def format_number(self, amount: object, language_tag: str = "tr-TR") -> str:
		cldr_format = self._provider.resolve(language_tag)
		exact = _exact_decimal(amount)
		is_negative = 1 if exact < 0 else 0
		magnitude = abs(exact)
		exponent = magnitude.as_tuple().exponent
		if isinstance(exponent, int) and exponent < 0:
			scale = -exponent
			whole_digits, fraction_digits = f"{magnitude:.{scale}f}".split(".")
		else:
			whole_digits, fraction_digits = f"{int(magnitude)}", ""
		grouped = _group_integer_digits(whole_digits, cldr_format.decimal_grouping, cldr_format.group_mark)
		body = f"{grouped}{cldr_format.decimal_mark}{fraction_digits}" if fraction_digits else grouped
		localized_body = _transliterate_digits(body, cldr_format.digits)
		return f"{cldr_format.decimal_prefix[is_negative]}{localized_body}{cldr_format.decimal_suffix[is_negative]}"

	def parse_number(self, raw_text: object, language_tag: str = "tr-TR") -> Decimal:
		cldr_format = self._provider.resolve(language_tag)
		if not isinstance(raw_text, str):
			raise ValueError("The number must be text.")
		digit_class = f"[{re.escape(cldr_format.digits)}]"
		group_escaped = re.escape(cldr_format.group_mark)
		decimal_escaped = re.escape(cldr_format.decimal_mark)
		primary, secondary = cldr_format.decimal_grouping[0], cldr_format.decimal_grouping[1]
		if 0 < primary < 100:
			step = secondary if 0 < secondary < 100 else primary
			grouped_whole = (
				rf"{digit_class}{{1,{step}}}(?:{group_escaped}{digit_class}{{{step}}})*"
				rf"{group_escaped}{digit_class}{{{primary}}}"
			)
			whole_pattern = rf"(?:{grouped_whole}|{digit_class}+)"
		else:
			whole_pattern = rf"{digit_class}+"
		pattern = rf"([+-]?)({whole_pattern})(?:{decimal_escaped}({digit_class}+))?"
		match = re.fullmatch(pattern, raw_text.strip())
		if not match:
			raise ValueError("The number is not in the language's format.")
		sign, whole_part, fraction_part = match.groups()
		to_ascii = str.maketrans(cldr_format.digits, ASCII_DIGITS)
		clean_whole = whole_part.replace(cldr_format.group_mark, "").translate(to_ascii)
		clean_fraction = fraction_part.translate(to_ascii) if fraction_part else ""
		canonical = sign + clean_whole + ("." + clean_fraction if clean_fraction else "")
		try:
			return Decimal(canonical)
		except InvalidOperation as error:
			raise ValueError("The number is not in the language's format.") from error


class LocaleMoneyFormatter:
	"""Format money using constructor-injected ISO 4217 table and CLDR provider (CC-P262)."""

	def __init__(
		self,
		currency_table: CurrencyTable | None = None,
		format_provider: CldrFormatProvider | None = None,
	) -> None:
		if currency_table is not None and not isinstance(currency_table, CurrencyTable):
			raise TypeError("LocaleMoneyFormatter currency_table must be a CurrencyTable.")
		if format_provider is not None and not callable(getattr(format_provider, "resolve", None)):
			raise TypeError("LocaleMoneyFormatter needs a format_provider with a resolve() method.")
		self._currencies = globals()["currency_table"]() if currency_table is None else currency_table
		self._provider = BabelCldrFormatProvider() if format_provider is None else format_provider

	def format_money(self, amount: object, currency_code: object, language_tag: str = "tr-TR") -> str:
		cldr_format = self._provider.resolve(language_tag)
		minor_digits = self._currencies.minor_units_for(currency_code)
		exact = _exact_decimal(amount)
		minor = Decimal(1).scaleb(-minor_digits)
		if exact.quantize(minor) != exact:
			raise ValueError("The amount has more digits than the currency's minor unit.")
		is_negative = 1 if exact < 0 else 0
		magnitude = abs(exact)
		if minor_digits == 0:
			whole_digits = f"{int(magnitude.quantize(minor))}"
			body = _group_integer_digits(whole_digits, cldr_format.currency_grouping, cldr_format.group_mark)
		else:
			whole_digits, fraction_digits = f"{magnitude:.{minor_digits}f}".split(".")
			grouped = _group_integer_digits(
				whole_digits, cldr_format.currency_grouping, cldr_format.group_mark
			)
			body = f"{grouped}{cldr_format.decimal_mark}{fraction_digits}"
		localized_body = _transliterate_digits(body, cldr_format.digits)
		sign_symbol = self._provider.currency_symbol(str(currency_code), cldr_format.locale_tag)
		prefix = cldr_format.currency_prefix[is_negative].replace("¤", sign_symbol)
		suffix = cldr_format.currency_suffix[is_negative].replace("¤", sign_symbol)
		return f"{prefix}{localized_body}{suffix}"


def parse_locale_number(raw_text, language_tag: str = "tr-TR") -> Decimal:
	"""Read number text written in the language's CLDR format as an exact Decimal (CC-155, CC-P262)."""
	return LocaleNumberFormatter().parse_number(raw_text, language_tag)


def format_locale_number(amount, language_tag: str = "tr-TR") -> str:
	"""Format an exact number using the language's CLDR grouping and `-u-nu` digit system (CC-P262)."""
	return LocaleNumberFormatter().format_number(amount, language_tag)


def round_cash_amount(amount, currency_code: str) -> Decimal:
	"""Round an exact amount to the currency's physical cash increment (CC-P262)."""
	return CashRounder().round_amount(amount, currency_code)


def parse_locale_date(raw_text, language_tag: str = "tr-TR") -> date:
	"""Read date text written in the language's order as a calendar date (CC-160).

	In Turkish the day comes first, then the month, then a four digit year: "29.02.2028".
	The day must exist in that month of that year. "29.02.2027" raises ValueError. It never
	rolls over to 1 March.
	"""
	parsed = parse_language_tag(language_tag)
	date_format = DATE_FORMATS.get(parsed[1]) if parsed else None
	if date_format is None:
		raise ValueError("No date format for this language.")
	if not isinstance(raw_text, str):
		raise ValueError("The date must be text.")
	order, mark = date_format
	separator = re.escape(mark)
	pattern = rf"([0-9]{{1,2}}){separator}([0-9]{{1,2}}){separator}([0-9]{{4}})"
	match = re.fullmatch(pattern, raw_text.strip(), re.ASCII)
	if not match:
		raise ValueError("The date is not in the language's format.")
	parts = dict(zip(order, (int(digits) for digits in match.groups()), strict=True))
	try:
		return date(parts["y"], parts["m"], parts["d"])
	except ValueError as error:
		raise ValueError("This day does not exist in the calendar.") from error


def format_locale_money(amount, currency_code, language_tag: str = "tr-TR") -> str:
	"""Show an amount in the language's CLDR format with ISO 4217 minor-unit digits (CC-156, CC-P262).

	The amount and the currency code arrive separately. Minor-unit digits come from
	`contracts/currencies.json` (`config/currencies.json`), and grouping, separators, currency signs
	and `-u-nu` digit systems come from CLDR. An unknown code or language raises ValueError.
	The amount is never rounded: use `round_cash_amount` explicitly for cash rounding.
	"""
	return LocaleMoneyFormatter().format_money(amount, currency_code, language_tag)
