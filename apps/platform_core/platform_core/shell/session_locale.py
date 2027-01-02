"""Locale fields of the bootstrap: language, region, time zone, currency and market (AJA-1767).

Each value is read on its own. The user setting comes first, then the tenant setting, then the
default. Choosing a language does not open a market or change the currency.

Settings live in Frappe defaults. They need no new DocType field:

- The user writes `market`, `country`, `measurement_system` and `density_hint` with the user as
  parent.
- The user's country selects the measurement system from `config/measurement_systems.json`, a
  copy of `contracts/locales.json` (CC-P247). An unknown country gives metric.
- The tenant writes `market`, `transaction_currency`, `display_currency`,
  `settlement_currency`, `reporting_currency` and `billing_country` as global defaults.
  Empty `display_currency`, `settlement_currency` and `reporting_currency` values fall back to
  `transaction_currency` (CC-P288).
- The interface language comes from one chain (CC-P268): the session (`_lang`), the user
  (`User.language`), the department (`locale_layer_resolvers` hook, empty in the core), the
  tenant (`System Settings.language`), the system (`default_language` in the site
  configuration) and en-GB. A closed session language is skipped. Its CLDR parents and en-GB
  form `fallback_chain`. Labels and notification emails read the same chain.
- The time zone comes from `User.time_zone`, then from the site time zone.

The script of the language gives `text_direction` (CC-P275). The user's country, then the language
region, gives `trend_colors` and the default `density_hint`.

The user's country gives `formats`: date, time, number, currency, first day of the week and paper
size (D-20). The language never decides them when the country is known. The rows are in
`config/country_formats.json`. Without a known country the chosen locale gives the formats from
`config/locale_formats.json` (CC-P334). A locale without a row uses the default locale of its
language, then en-GB. Both files are copies of `contracts/locales.json`.

A stored instant stays in UTC. `show_instant` adds its wall time in the user's time zone (CC-157).

Labels shown to a user are translated along the fallback chain of the user's locale (CC-159,
CC-P268). A label without a translation shows its readable source title, never a raw key.
"""

import json
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import frappe

from platform_core.collation import (
	ALPHABET_RANKS,
	DOTTED_I_CASE,
	SEARCH_CASE_RULES,
	TURKISH_ALPHABET,
	TURKISH_CIRCUMFLEX,
	TURKISH_LETTER_RANK,
)
from platform_core.locale_chain import (
	DEFAULT_LANGUAGE_TAG,
	fallback_chain,
	is_open_language,
	parse_language_tag,
	resolve_locale_chain,
	unicode_keywords,
)
from platform_core.market_gate import open_markets
from platform_core.sdk.search import SearchAnalyzer, TurkishStemmer, WordSegmenter
from platform_core.shell import (
	field_sensitivity as _field_sensitivity,
	locale_text_search as _locale_text_search,
	phone_standardizer as _phone_standardizer,
	province_district as _province_district,
)
from platform_core.shell.field_sensitivity import (
	AUTONAME_FIELD_PART,
	CLOSED_SENSITIVITY_RULE,
	DEFAULT_VISIBLE_TAIL_DIGITS,
	MAX_VISIBLE_TAIL_DIGITS,
	SENSITIVITY_CONFIG_KEY,
	SENSITIVITY_HOOK_NAME,
	SENSITIVITY_RULE_KEYS,
	FieldSensitivityPolicy,
	FieldSensitivityRule,
	IdentityTailFormatter,
	IdentityViewMasker,
	RoleReader,
	SessionRoleReader,
	SiteFieldSensitivityPolicy,
	StaticFieldSensitivityPolicy,
	_parse_sensitivity_spec,
	_resolve_doctype_entry,
	_resolve_policy_mapping,
	autoname_source_fields,
	mask_identity_for_view,
)
from platform_core.shell.locale_number_money import (
	ASCII_DIGITS,
	BCP47_SUBTAG,
	BCP47_VARIANT,
	CLDR_NUMBERING_DIGITS,
	CURRENCIES_FILE,
	CURRENCY,
	DATE_FORMATS,
	MAX_CURRENCY_MINOR_UNITS,
	UNDETERMINED_LANGUAGES,
	BabelCldrFormatProvider,
	CashRounder,
	CldrFormatProvider,
	CldrLocaleFormat,
	CurrencyTable,
	LocaleMoneyFormatter,
	LocaleNumberFormatter,
	ParsedFormattingLocaleTag,
	_CLDR_DIGIT_ZERO_CODEPOINTS,
	_exact_decimal,
	_group_integer_digits,
	_read_currencies_file,
	_transliterate_digits,
	currency_table,
	format_locale_money,
	format_locale_number,
	parse_formatting_locale_tag,
	parse_locale_date,
	parse_locale_number,
	round_cash_amount,
)
from platform_core.shell.locale_text_search import (
	DefaultSearchAnalyzer,
	SimpleTurkishStemmer,
	SimpleWordSegmenter,
	_base_language,
	collation_key,
	fold_search_text,
	lower,
	search_text_matches,
	upper,
)
from platform_core.shell.phone_standardizer import (
	COUNTRY,
	COUNTRY_NAMES,
	E164_PHONE,
	PHONE_REGION_RULES,
	PHONE_REGIONS,
	TENANT,
	TURKEY_PHONE_RULE,
	PhoneNumberParser,
	PhoneNumberProvider,
	PhonenumbersProvider,
	PhoneRegionRule,
	PhoneStandardizer,
	RegionReader,
	SessionRegionReader,
	StandardizedPhoneNumber,
	_code,
	_DEFAULT_PHONE_PROVIDER,
	_extract_phone_digits,
	_resolve_country_setting,
	_resolve_phone_region,
	parse_locale_phone,
)
from platform_core.shell.province_district import (
	ADDRESS_CATALOGUE_READY_KEY,
	DEFAULT_DISTRICT_CATALOGUE_APP,
	DEFAULT_DISTRICT_CATALOGUE_DOCTYPE,
	MAX_ADDRESS_CATALOGUE_ROWS,
	AddressCatalogueProvider,
	ProvinceDistrictSelector,
	ProvinceDistrictState,
	SiteAddressCatalogueProvider,
	_clean_place_name,
	_match_catalogue_entry,
	_same_place_name,
	_turkish_sort_key,
)
from platform_core.text_direction import text_direction
from platform_core.time_values import instant_payload

for _part in (_locale_text_search, _province_district, _field_sensitivity, _phone_standardizer):
	_part.bind_runtime(sys.modules[__name__])

MARKET_CURRENCIES = {"TR": "TRY", "DE": "EUR", "GB": "GBP"}
MEASUREMENT_SYSTEMS = ("metric", "imperial")
# Copy of `measurement_systems` in contracts/locales.json. The app is installed without that folder.
# CC-P275: regions where a rising value is red and the screen is dense by default.
RED_RISE_REGIONS = frozenset({"CN", "JP", "KR"})
COMPACT_REGIONS = frozenset({"CN", "JP", "KR"})
DENSITY_HINTS = ("comfortable", "compact")
CURRENCY_ROLE_KEYS = (
	"transaction_currency",
	"display_currency",
	"settlement_currency",
	"reporting_currency",
)
MEASUREMENT_SYSTEMS_FILE = Path(__file__).resolve().parents[1] / "config" / "measurement_systems.json"
# Copy of `locale_formats` in contracts/locales.json (CC-P334). One row per market locale.
LOCALE_FORMATS_FILE = Path(__file__).resolve().parents[1] / "config" / "locale_formats.json"
# Copy of `country_formats` in contracts/locales.json (D-20). One row per country in scope.
COUNTRY_FORMATS_FILE = Path(__file__).resolve().parents[1] / "config" / "country_formats.json"

TIME_ZONE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")
# Source text is written in British English, so an English reader sees the source (Decision 44).
SOURCE_LANGUAGE = "en"
# A translation key such as "platform_core.label.due_date". A readable title has spaces or capitals.
TRANSLATION_KEY = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")


@dataclass(frozen=True, slots=True)
class TenantCurrencyRoles:
	"""Four distinct currency roles configured for a tenant site (CC-P288)."""

	transaction_currency: str | None
	display_currency: str | None
	settlement_currency: str | None
	reporting_currency: str | None

	def to_dict(self) -> dict[str, str | None]:
		return {
			"transaction_currency": self.transaction_currency,
			"display_currency": self.display_currency,
			"settlement_currency": self.settlement_currency,
			"reporting_currency": self.reporting_currency,
		}


class TenantDefaultStore(Protocol):
	"""Port reading and writing tenant-wide currency role defaults."""

	def read_default(self, key: str) -> object: ...

	def write_default(self, key: str, currency_code: str | None) -> None: ...


class SiteTenantDefaultStore:
	"""Frappe global-defaults adapter for tenant currency role settings."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _database(self) -> Any:
		active = frappe if self._runtime is None else self._runtime
		return getattr(active, "db", None)

	def read_default(self, key: str) -> object:
		database = self._database()
		if database is None or not callable(getattr(database, "get_default", None)):
			return None
		return database.get_default(key)

	def write_default(self, key: str, currency_code: str | None) -> None:
		database = self._database()
		if database is None or not callable(getattr(database, "set_default", None)):
			raise RuntimeError("SiteTenantDefaultStore requires an active Frappe site database.")
		database.set_default(key, currency_code)


class TenantCurrencyResolver:
	"""Resolve and update the four currency roles of a tenant through an injected store (CC-P288).

	`display_currency`, `settlement_currency` and `reporting_currency` each read their own
	tenant setting first and fall back to `transaction_currency` when empty.
	"""

	def __init__(
		self,
		store: TenantDefaultStore | None = None,
		market_currencies: Mapping[str, str] | None = None,
	) -> None:
		if store is not None and not callable(getattr(store, "read_default", None)):
			raise TypeError("TenantCurrencyResolver needs a store with a read_default(key) method.")
		if market_currencies is not None and not isinstance(market_currencies, Mapping):
			raise TypeError("TenantCurrencyResolver market_currencies must be a mapping.")
		self._store: TenantDefaultStore = SiteTenantDefaultStore() if store is None else store
		self._market_currencies = (
			dict(MARKET_CURRENCIES) if market_currencies is None else dict(market_currencies)
		)

	def resolve(self, *, market: str | None = None) -> TenantCurrencyRoles:
		transaction = _code(self._store.read_default("transaction_currency"), CURRENCY) or (
			self._market_currencies.get(market) if market else None
		)
		display = _code(self._store.read_default("display_currency"), CURRENCY) or transaction
		settlement = _code(self._store.read_default("settlement_currency"), CURRENCY) or transaction
		reporting = _code(self._store.read_default("reporting_currency"), CURRENCY) or transaction
		return TenantCurrencyRoles(
			transaction_currency=transaction,
			display_currency=display,
			settlement_currency=settlement,
			reporting_currency=reporting,
		)

	def set_currency_role(self, role: str, currency_code: str | None) -> None:
		if role not in CURRENCY_ROLE_KEYS:
			frappe.throw(
				frappe._("Unknown tenant currency role.", context="platform_core.locale"),
				frappe.ValidationError,
			)
		if currency_code is None or (isinstance(currency_code, str) and not currency_code.strip()):
			self._store.write_default(role, None)
			return
		cleaned = _code(currency_code, CURRENCY)
		if cleaned is None:
			frappe.throw(
				frappe._("Enter a three-letter ISO 4217 currency code.", context="platform_core.locale"),
				frappe.ValidationError,
			)
		self._store.write_default(role, cleaned)


def set_tenant_currency(role: str, currency_code: str | None) -> None:
	"""Write or clear one of the four tenant currency role defaults (CC-P288)."""
	TenantCurrencyResolver().set_currency_role(role, currency_code)


def get_locale(user: str) -> dict:
	"""Locale of the session as the contract's Locale component. Reads only."""
	chain = resolve_locale_chain(user, site=frappe)
	language_tag, language, region = chain.language_tag, chain.language, chain.region
	content = parse_language_tag(frappe.db.get_default("content_language", user))
	# One list for the bootstrap and the purchase gate: `config/open_markets.json` (AJA-1932).
	markets = open_markets()
	market = _market(user, markets)
	cultural_region = user_region(user, region)
	currencies = TenantCurrencyResolver().resolve(market=market)
	return {
		"language_tag": language_tag,
		"formatting_preferences": _formatting_preferences(language_tag, user),
		"content_language": content[1] if content else language,
		"jurisdiction": _code(frappe.db.get_default("jurisdiction", user), COUNTRY),
		"language": language,
		"region": region,
		"time_zone": _time_zone(user),
		**currencies.to_dict(),
		"billing_country": _code(frappe.db.get_default("billing_country"), COUNTRY),
		"measurement_system": MeasurementSystemResolver().for_user(user),
		"text_direction": text_direction(language_tag),
		"trend_colors": trend_colors(cultural_region),
		"density_hint": density_hint(user, cultural_region),
		"selected_market": market,
		"open_markets": markets,
		"fallback_chain": list(chain.fallback_chain),
		"formats": user_formats(user, language_tag),
	}


@cache
def measurement_system_table() -> tuple[str, Mapping[str, str]]:
	"""Default system and the system of each country, as listed in contracts/locales.json."""
	table = json.loads(MEASUREMENT_SYSTEMS_FILE.read_text(encoding="utf-8"))
	return table["default"], dict(table["countries"])


@cache
def locale_format_table() -> tuple[Mapping[str, str], Mapping[str, Mapping[str, str]]]:
	"""Default locale of each language and the formats of each locale, as in contracts/locales.json."""
	table = json.loads(LOCALE_FORMATS_FILE.read_text(encoding="utf-8"))
	return dict(table["language_defaults"]), {tag: dict(row) for tag, row in table["locales"].items()}


def formats_tag(user: str, language_tag: str) -> str:
	"""Tag that gives the regional formats: the interface language, or a closed stored language.

	A user or a company may have stored German before it closed (D-19). The texts then come from an
	open language. The dates and numbers stay German, so 1.234,56 never turns into 1,234.56.
	"""
	language_defaults, _locales = locale_format_table()
	for stored in (
		frappe.db.get_value("User", user, "language"),
		frappe.db.get_single_value("System Settings", "language"),
	):
		if parsed := parse_language_tag(stored):
			known = parsed[1] in language_defaults or parsed[2] in country_format_table()
			keeps_formats = known and not is_open_language(parsed[0])
			return parsed[0] if keeps_formats else language_tag
	return language_tag


def regional_formats(language_tag) -> dict[str, str]:
	"""Default formats of a locale (CC-P334). Reads only.

	The fallback chain of the tag is searched first: de-CH gives its own row. Then the default
	locale of the tag's language: de-AT gives de-DE. A tag without either gives en-GB.
	`locale` names the row that was used.
	"""
	language_defaults, locales = locale_format_table()
	parsed = parse_language_tag(language_tag)
	candidates = list(fallback_chain(parsed[0])) if parsed else []
	if parsed and parsed[1] in language_defaults:
		candidates.insert(len(candidates) - 1, language_defaults[parsed[1]])
	candidates.append(DEFAULT_LANGUAGE_TAG)
	tag = next(candidate for candidate in candidates if candidate in locales)
	return {"locale": tag, **locales[tag]}


@cache
def country_format_table() -> Mapping[str, Mapping[str, str]]:
	"""Formats of each country in scope, as in contracts/locales.json."""
	table = json.loads(COUNTRY_FORMATS_FILE.read_text(encoding="utf-8"))
	return {country: dict(row) for country, row in table["countries"].items()}


def country_formats(country: str | None, language_tag: str) -> dict[str, str] | None:
	"""Formats of a country (D-20), or None when no table has the country.

	A country with several languages has a row for each in the locale table: Canada gives fr-CA to a
	French reader and en-CA to everyone else.
	"""
	if not country:
		return None
	parsed = parse_language_tag(language_tag)
	_defaults, locales = locale_format_table()
	tag = f"{parsed[1]}-{country}" if parsed else ""
	if tag in locales:
		return {"locale": tag, **locales[tag]}
	row = country_format_table().get(country)
	return dict(row) if row else None


def user_formats(user: str, language_tag: str) -> dict[str, str]:
	"""Formats of a user (D-20): the user's country first.

	Without a known country the region of a closed stored language decides, such as KR for ko-KR.
	Then the language of `formats_tag` decides, so a user with the stored language de keeps the
	German formats and a user without any setting gets the formats of the interface language.
	"""
	if formats := country_formats(user_country(user), language_tag):
		return formats
	tag = formats_tag(user, language_tag)
	parsed = parse_language_tag(tag)
	if parsed and not is_open_language(tag) and (formats := country_formats(parsed[2], tag)):
		return formats
	return regional_formats(tag)


class MeasurementSystemResolver:
	"""Pick the measurement system of a user from the user's country (CC-P247).

	The user's own choice comes first. Then the system of the user's country. A user whose country
	is missing or not in the table gets the default, metric. The interface language never decides.
	"""

	def __init__(
		self,
		table: tuple[str, Mapping[str, str]] | None = None,
		country_reader: Callable[[str], str | None] | None = None,
	) -> None:
		default, countries = measurement_system_table() if table is None else table
		if default not in MEASUREMENT_SYSTEMS or any(
			system not in MEASUREMENT_SYSTEMS for system in countries.values()
		):
			raise ValueError("A measurement system must be metric or imperial.")
		self._default = default
		self._countries = countries
		self._country_reader = user_country if country_reader is None else country_reader

	def for_country(self, country: str | None) -> str:
		code = _code(country, COUNTRY)
		return self._countries.get(code, self._default) if code else self._default

	def for_user(self, user: str) -> str:
		choice = frappe.db.get_default("measurement_system", user)
		if choice in MEASUREMENT_SYSTEMS:
			return choice
		return self.for_country(self._country_reader(user))


def user_country(user: str) -> str | None:
	"""ISO 3166-1 alpha-2 code of the user's own country setting, or None when it is unknown.

	The setting may hold the code, such as "US", or a Frappe Country name, such as "United States".
	"""
	raw_country = frappe.db.get_default("country", user)
	if not isinstance(raw_country, str) or not raw_country.strip():
		return None
	cleaned = raw_country.strip()
	if cleaned in COUNTRY_NAMES:
		return COUNTRY_NAMES[cleaned]
	if code := _code(cleaned, COUNTRY):
		return code
	return _code(frappe.db.get_value("Country", cleaned, "code"), COUNTRY)


def user_region(user: str, language_region: str | None = None) -> str | None:
	"""Region of the user for cultural defaults: the user's country, then the language region.

	Without `language_region` the region of the user's stored language is read from the locale
	chain (CC-P268), such as "TR" for tr-TR. The CSV export reads its decimal mark this way (CC-P276).
	"""
	if language_region is None:
		language_region = resolve_locale_chain(user, site=frappe, with_session=False).region
	return user_country(user) or _code(language_region, COUNTRY)


def trend_colors(region: str | None) -> dict[str, str]:
	"""Colours of a rise and a fall (CC-P275). A rise is red in CN, JP and KR, green elsewhere."""
	if region in RED_RISE_REGIONS:
		return {"increase": "red", "decrease": "green"}
	return {"increase": "green", "decrease": "red"}


def density_hint(user: str, region: str | None) -> str:
	"""Suggested screen density (CC-P275). The user's choice first, then the region default."""
	choice = frappe.db.get_default("density_hint", user)
	if choice in DENSITY_HINTS:
		return choice
	return "compact" if region in COMPACT_REGIONS else "comfortable"


def set_density_hint(user: str, density: str) -> None:
	"""Write the user's own choice of screen density to the user setting."""
	if density not in DENSITY_HINTS:
		frappe.throw(
			frappe._("Choose comfortable or compact.", context="platform_core.locale"),
			frappe.ValidationError,
		)
	frappe.db.set_default("density_hint", density, user)


def show_instant(instant, user: str) -> dict[str, str]:
	"""Show one stored instant in the user's time zone (CC-157). Reads only.

	`at` is the stored UTC instant and never changes with the user. `at_local` is the wall time in
	the user's zone, such as 2027-01-02T01:30:00+03:00 in Europe/Istanbul for 2027-01-01T22:30Z.
	"""
	return instant_payload(instant, _time_zone(user))


def set_measurement_system(user: str, system: str) -> None:
	"""Write the user's own choice of measurement system to the user setting."""
	if system not in MEASUREMENT_SYSTEMS:
		frappe.throw(
			frappe._("Choose metric or imperial.", context="platform_core.locale"), frappe.ValidationError
		)
	frappe.db.set_default("measurement_system", system, user)


def label_translator(user: str, *, misses=None):
	"""Return a function that translates a label for the user (CC-159).

	The fallback chain of `resolve_locale_chain` is tried in order (CC-P268). For example de-AT,
	then de. An English language ends the search, because the source text is English. A missing translation gives the readable source
	title. A label that is a raw translation key gives `fallback_title` instead of the key.
	"""
	languages = resolve_locale_chain(user, site=frappe).fallback_chain

	def translate(
		source: str, *, context: str | None = None, fallback_title: str = "", is_label: bool = True
	) -> str:
		if not isinstance(source, str) or not source.strip():
			return source
		readable = (fallback_title or _key_title(source)) if is_translation_key(source) else source
		for language in languages:
			if language.split("-")[0] == SOURCE_LANGUAGE:
				break
			catalog = get_all_translations(language) or {}
			for lookup in ((f"{source}:{context}",) if context else ()) + (source,):
				translated = catalog.get(lookup)
				if isinstance(translated, str) and translated.strip() and not is_translation_key(translated):
					return translated
		if is_label and misses is not None and languages and languages[0].split("-")[0] != SOURCE_LANGUAGE:
			misses[languages[0]] += 1
		return readable

	return translate


def get_all_translations(language: str) -> dict:
	"""Frappe's translation catalogue for one language (CC-159).

	Frappe is imported on use, as in `_time_zone`, so stand-in tests can load this module.
	"""
	from frappe.translate import get_all_translations as frappe_translations

	return frappe_translations(language)


def is_translation_key(text) -> bool:
	"""Tell whether the text is a raw translation key rather than words for a reader."""
	return isinstance(text, str) and bool(TRANSLATION_KEY.match(text.strip()))


PREFERENCE_PATTERNS = {
	"hc": re.compile(r"h11|h12|h23|h24"),
	"fw": re.compile(r"mon|tue|wed|thu|fri|sat|sun"),
	"nu": re.compile(r"[a-z0-9]{3,8}"),
	"ca": re.compile(r"[a-z0-9]{3,8}(?:-[a-z0-9]{3,8})*"),
	"ms": re.compile(r"metric|ussystem|uksystem"),
}


def _formatting_preferences(tag: str, user: str) -> dict[str, str]:
	extension = tag.partition("-u-")[2]
	keywords = unicode_keywords(extension) if extension else {}
	stored = frappe.db.get_default("formatting_preferences", user)
	if isinstance(stored, str):
		try:
			stored = json.loads(stored)
		except ValueError:
			stored = None
	preferences = {}
	for source in (keywords, stored):
		if isinstance(source, dict):
			for key, pattern in PREFERENCE_PATTERNS.items():
				preference = source.get(key)
				if isinstance(preference, str) and pattern.fullmatch(preference):
					preferences[key] = preference
	return preferences


def user_decimal_mark(user: str) -> str:
	"""Decimal mark of an exported file. It is the mark of `locale.formats`, which the screen uses."""
	formats = user_formats(user, resolve_locale_chain(user, site=frappe).language_tag)
	return "," if formats["number_format"].rstrip("#").endswith(",") else "."


def _key_title(key: str) -> str:
	"""Readable title from the last part of a raw key, such as "Due Date" for "label.due_date"."""
	return key.strip().rsplit(".", 1)[-1].replace("_", " ").strip().title()


def _time_zone(user: str) -> str:
	from frappe.utils import get_system_timezone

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
