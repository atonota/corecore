"""Locale fields of the bootstrap: language, region, time zone, currency and market (AJA-1767).

Each value is read on its own. The user setting comes first, then the tenant setting, then the
default. Choosing a language does not open a market or change the currency.

Settings live in Frappe defaults. They need no new DocType field:

- The user writes `market` and `measurement_system` with the user as parent.
- The tenant writes `market`, `transaction_currency` and `billing_country` as global defaults.
- The interface language comes from `User.language`, then from `System Settings.language`.
- The time zone comes from `User.time_zone`, then from the site time zone.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Protocol
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_system_timezone

from platform_core.market_gate import open_markets

# Decision 44: British English when the user and the tenant have no language.
DEFAULT_LANGUAGE_TAG = "en-GB"
# Currency of a market. A market without a row gives no currency.
MARKET_CURRENCIES = {"TR": "TRY", "DE": "EUR", "GB": "GBP"}
# Regions whose road distances use miles. Every other region uses the metric system.
IMPERIAL_REGIONS = frozenset({"GB", "US"})
MEASUREMENT_SYSTEMS = ("metric", "imperial")

TENANT = "__default"
LANGUAGE_TAG = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|[0-9]{3}))?$")
TIME_ZONE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")
CURRENCY = re.compile(r"^[A-Z]{3}$")
COUNTRY = re.compile(r"^[A-Z]{2}$")
# Group mark and decimal mark of a language (CC-155). A language without a row is rejected.
NUMBER_MARKS = {"tr": (".", ",")}
COUNTRY_NAMES = {"Türkiye": "TR", "Turkey": "TR"}


@dataclass(frozen=True, slots=True)
class StandardizedPhoneNumber:
	"""Canonical E.164 stored value kept separate from its human-readable display text (CC-162)."""

	region: str
	country_code: str
	national_number: str
	standard: str
	display: str


@dataclass(frozen=True, slots=True)
class PhoneRegionRule:
	"""Numbering rule of one region for local and international phone numbers (CC-162)."""

	region: str
	country_code: str
	international_prefix: str
	trunk_prefix: str
	national_length: int
	national_pattern: re.Pattern[str]
	display_groups: tuple[int, ...]

	def format_display(self, national_number: str) -> str:
		parts = []
		cursor = 0
		for width in self.display_groups:
			parts.append(national_number[cursor : cursor + width])
			cursor += width
		if cursor < len(national_number):
			parts.append(national_number[cursor:])
		return f"+{self.country_code} " + " ".join(parts)


TURKEY_PHONE_RULE = PhoneRegionRule(
	region="TR",
	country_code="90",
	international_prefix="00",
	trunk_prefix="0",
	national_length=10,
	national_pattern=re.compile(r"^(?:[2-5][0-9]{2}|800|850)[0-9]{7}$", re.ASCII),
	display_groups=(3, 3, 2, 2),
)
PHONE_REGION_RULES: dict[str, PhoneRegionRule] = {"TR": TURKEY_PHONE_RULE}


class RegionReader(Protocol):
	"""Service that resolves the phone region of a session or tenant."""

	def region_for(self, user: str | None = None) -> str | None: ...


class SessionRegionReader:
	"""Read the active phone region from user and tenant settings without coupling to UI language."""

	def region_for(self, user: str | None = None) -> str | None:
		active_user = user or getattr(getattr(frappe, "session", None), "user", None)
		db = getattr(frappe, "db", None)
		if db is not None and hasattr(db, "get_default"):
			if active_user:
				if user_market := _code(db.get_default("market", active_user), COUNTRY):
					return user_market
			if billing_country := _code(db.get_default("billing_country"), COUNTRY):
				return billing_country
			if tenant_market := _code(db.get_default("market", TENANT), COUNTRY):
				return tenant_market
		if db is not None:
			raw_country = (
				db.get_single_value("System Settings", "country") if hasattr(db, "get_single_value") else None
			)
			if not raw_country and hasattr(db, "get_default"):
				raw_country = db.get_default("country")
			if isinstance(raw_country, str):
				cleaned_country = raw_country.strip()
				if cleaned_country in COUNTRY_NAMES:
					return COUNTRY_NAMES[cleaned_country]
				if country_code := _code(cleaned_country, COUNTRY):
					return country_code
			for raw_language in (
				db.get_value("User", active_user, "language")
				if active_user and hasattr(db, "get_value")
				else None,
				db.get_single_value("System Settings", "language")
				if hasattr(db, "get_single_value")
				else None,
			):
				if (parsed := parse_language_tag(raw_language)) and parsed[2]:
					return parsed[2]
		markets = open_markets()
		if len(markets) == 1:
			return markets[0]
		if active_user and db is not None:
			return _language(active_user)[2]
		return None


class PhoneNumberParser:
	"""Parse phone text for an explicit region without inventing missing digits (CC-162)."""

	def __init__(self, rules: Mapping[str, PhoneRegionRule] | None = None) -> None:
		if rules is not None and not isinstance(rules, Mapping):
			raise TypeError("PhoneNumberParser rules must be a mapping.")
		source_rules = PHONE_REGION_RULES if rules is None else rules
		self._rules = dict(source_rules)
		self._by_country_code = {rule.country_code: rule for rule in self._rules.values()}

	def parse(self, raw_phone: object, region: object = None) -> StandardizedPhoneNumber:
		region_code = _resolve_phone_region(region)
		has_plus, digits = _extract_phone_digits(raw_phone)
		if has_plus:
			rule, national_digits = self._split_country_code(digits)
		else:
			rule = self._rules.get(region_code) if region_code else None
			if rule is None:
				raise ValueError("No phone rule for this region.")
			if rule.international_prefix and digits.startswith(rule.international_prefix):
				after_prefix = digits[len(rule.international_prefix) :]
				rule, national_digits = self._split_country_code(after_prefix)
			elif rule.trunk_prefix and digits.startswith(rule.trunk_prefix):
				national_digits = digits[len(rule.trunk_prefix) :]
			else:
				national_digits = digits
		if len(national_digits) != rule.national_length or not rule.national_pattern.fullmatch(
			national_digits
		):
			raise ValueError("The phone number is incomplete or invalid for this region.")
		return StandardizedPhoneNumber(
			region=rule.region,
			country_code=rule.country_code,
			national_number=national_digits,
			standard=f"+{rule.country_code}{national_digits}",
			display=rule.format_display(national_digits),
		)

	def _split_country_code(self, digits: str) -> tuple[PhoneRegionRule, str]:
		for code, rule in self._by_country_code.items():
			if digits.startswith(code):
				return rule, digits[len(code) :]
		raise ValueError("Unsupported phone country code.")


class PhoneStandardizer:
	"""Standardize phone numbers using constructor-injected parser and region services (CC-162)."""

	def __init__(
		self,
		parser: PhoneNumberParser | None = None,
		region_reader: RegionReader | None = None,
	) -> None:
		if parser is not None and not callable(getattr(parser, "parse", None)):
			raise TypeError("PhoneStandardizer needs a parser with a parse() method.")
		if region_reader is not None and not callable(getattr(region_reader, "region_for", None)):
			raise TypeError("PhoneStandardizer needs a region_reader with a region_for() method.")
		self._parser = PhoneNumberParser() if parser is None else parser
		self._region_reader = SessionRegionReader() if region_reader is None else region_reader

	def standardize(
		self,
		raw_phone: object,
		*,
		region: str | None = None,
		user: str | None = None,
	) -> StandardizedPhoneNumber:
		resolved_region = self._region_reader.region_for(user) if region is None else region
		return self._parser.parse(raw_phone, resolved_region)

	def for_storage(
		self,
		raw_phone: object,
		*,
		region: str | None = None,
		user: str | None = None,
	) -> str:
		return self.standardize(raw_phone, region=region, user=user).standard

	def for_display(
		self,
		raw_phone: object,
		*,
		region: str | None = None,
		user: str | None = None,
	) -> str:
		return self.standardize(raw_phone, region=region, user=user).display


def get_locale(user: str) -> dict:
	"""Locale of the session as the contract's Locale component. Reads only."""
	language_tag, language, region = _language(user)
	# One list for the bootstrap and the purchase gate: `config/open_markets.json` (AJA-1932).
	markets = open_markets()
	market = _market(user, markets)
	return {
		"language_tag": language_tag,
		"language": language,
		"region": region,
		"time_zone": _time_zone(user),
		"transaction_currency": _code(frappe.db.get_default("transaction_currency"), CURRENCY)
		or MARKET_CURRENCIES.get(market),
		"billing_country": _code(frappe.db.get_default("billing_country"), COUNTRY),
		"measurement_system": _measurement_system(user, region),
		"selected_market": market,
		"open_markets": markets,
	}


def set_measurement_system(user: str, system: str) -> None:
	"""Write the user's own choice of measurement system to the user setting."""
	if system not in MEASUREMENT_SYSTEMS:
		frappe.throw(
			frappe._("Choose metric or imperial.", context="platform_core.locale"), frappe.ValidationError
		)
	frappe.db.set_default("measurement_system", system, user)


def parse_locale_number(raw_text, language_tag: str = "tr-TR") -> Decimal:
	"""Read number text written in the language's format as an exact Decimal (CC-155).

	In Turkish the dot groups thousands and the comma marks the decimals, so "1.234,50" is 1234.50.
	Groups have exactly three digits. Text that fits no single reading, such as "1,2,3", raises
	ValueError. The value is never rounded through a float.
	"""
	parsed = parse_language_tag(language_tag)
	marks = NUMBER_MARKS.get(parsed[1]) if parsed else None
	if marks is None:
		raise ValueError("No number format for this language.")
	if not isinstance(raw_text, str):
		raise ValueError("The number must be text.")
	group, decimal = (re.escape(mark) for mark in marks)
	pattern = rf"([+-]?)([0-9]{{1,3}}(?:{group}[0-9]{{3}})+|[0-9]+)(?:{decimal}([0-9]+))?"
	match = re.fullmatch(pattern, raw_text.strip(), re.ASCII)
	if not match:
		raise ValueError("The number is not in the language's format.")
	sign, whole, fraction = match.groups()
	digits = sign + whole.replace(marks[0], "") + ("." + fraction if fraction else "")
	try:
		return Decimal(digits)
	except InvalidOperation as error:
		raise ValueError("The number is not in the language's format.") from error


def parse_locale_phone(raw_phone: object, region: str = "TR") -> StandardizedPhoneNumber:
	"""Parse phone text for `region` into separate canonical storage and display forms (CC-162)."""
	return PhoneNumberParser().parse(raw_phone, region)


def _extract_phone_digits(raw_phone: object) -> tuple[bool, str]:
	if not isinstance(raw_phone, str):
		raise ValueError("The phone number must be text.")
	trimmed = raw_phone.strip()
	if not trimmed:
		raise ValueError("The phone number must not be empty.")
	has_plus = trimmed.startswith("+")
	body = trimmed[1:].strip() if has_plus else trimmed
	if not body or body[0] in ".-" or body[-1] in ".-":
		raise ValueError("The phone number is malformed.")
	in_parens = False
	group_digits = 0
	digits_list: list[str] = []
	for char in body:
		if char.isascii() and char.isdigit():
			digits_list.append(char)
			if in_parens:
				group_digits += 1
		elif char == "(":
			if in_parens:
				raise ValueError("Nested parentheses are not valid in a phone number.")
			in_parens = True
			group_digits = 0
		elif char == ")":
			if not in_parens or group_digits == 0:
				raise ValueError("Unbalanced parentheses in the phone number.")
			in_parens = False
		elif char in " .-":
			continue
		else:
			raise ValueError("The phone number contains invalid characters.")
	if in_parens or not digits_list:
		raise ValueError("The phone number is malformed.")
	return has_plus, "".join(digits_list)


def _resolve_phone_region(region: object) -> str | None:
	if region is None:
		return None
	if not isinstance(region, str) or not region.strip():
		raise ValueError("Invalid phone region.")
	if country := _code(region, COUNTRY):
		return country
	if (parsed := parse_language_tag(region)) and parsed[2]:
		return parsed[2]
	raise ValueError("Invalid phone region.")


def parse_language_tag(raw_tag) -> tuple[str, str, str | None] | None:
	"""Split a language tag such as en-GB or en-gb into the tag, language and region."""
	if not isinstance(raw_tag, str) or not raw_tag.strip():
		return None
	parts = raw_tag.strip().replace("_", "-").split("-")
	normal = [parts[0].lower()]
	for part in parts[1:]:
		normal.append(part.title() if len(part) == 4 else part.upper())
	tag = "-".join(normal)
	match = LANGUAGE_TAG.match(tag)
	if not match:
		return None
	return tag, match.group(1), match.group(3) if match.group(3) and match.group(3).isalpha() else None


def _language(user: str) -> tuple[str, str, str | None]:
	for raw_language in (
		frappe.db.get_value("User", user, "language"),
		frappe.db.get_single_value("System Settings", "language"),
	):
		if parsed := parse_language_tag(raw_language):
			return parsed
	return parse_language_tag(DEFAULT_LANGUAGE_TAG)


def _time_zone(user: str) -> str:
	site = get_system_timezone()
	for candidate_zone in (frappe.db.get_value("User", user, "time_zone"), site):
		if _valid_time_zone(candidate_zone):
			return candidate_zone
	return "UTC"


def _valid_time_zone(zone_name) -> bool:
	if not isinstance(zone_name, str) or not TIME_ZONE.match(zone_name):
		return False
	try:
		ZoneInfo(zone_name)
	except (ValueError, KeyError, OSError):
		return False
	return True


def _market(user: str, markets: list[str]) -> str | None:
	stored = _code(frappe.db.get_default("market", user), COUNTRY) or _code(
		frappe.db.get_default("market", TENANT), COUNTRY
	)
	if stored is None:
		return markets[0] if markets else None
	return stored if stored in markets else None


def _measurement_system(user: str, region: str | None) -> str:
	choice = frappe.db.get_default("measurement_system", user)
	if choice in MEASUREMENT_SYSTEMS:
		return choice
	return "imperial" if region in IMPERIAL_REGIONS else "metric"


def _code(raw_code, pattern: re.Pattern) -> str | None:
	if not isinstance(raw_code, str):
		return None
	code = raw_code.strip().upper()
	return code if pattern.match(code) else None
