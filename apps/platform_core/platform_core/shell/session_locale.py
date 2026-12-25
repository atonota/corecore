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
from datetime import date
from decimal import Decimal, InvalidOperation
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
# Order of day, month and year in a written date, and the mark between them (CC-160).
DATE_FORMATS = {"tr": ("dmy", ".")}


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
