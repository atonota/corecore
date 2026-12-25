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
import unicodedata
from collections.abc import Mapping, Sequence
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
# Capital letters whose small letter differs from the Unicode default in a language (CC-158).
# Turkish and Azerbaijani pair the dotted capital I with i and the dotless capital I with the dotless i.
DOTTED_I_CASE = {"İ": "i", "I": "ı"}
SEARCH_CASE_RULES = {"tr": DOTTED_I_CASE, "az": DOTTED_I_CASE}
TURKISH_ALPHABET = "0123456789abcçdefgğhıijklmnoöpqrsştuüvwxyz"
TURKISH_LETTER_RANK = {letter: rank for rank, letter in enumerate(TURKISH_ALPHABET)}
TURKISH_CIRCUMFLEX = str.maketrans({"â": "a", "î": "i", "û": "u"})
DEFAULT_DISTRICT_CATALOGUE_DOCTYPE = "TRL District"
DEFAULT_DISTRICT_CATALOGUE_APP = "tr_localization"
MAX_ADDRESS_CATALOGUE_ROWS = 2000


def _turkish_sort_key(place_name: str) -> tuple[tuple[int, int], ...]:
	folded = fold_search_text(place_name, "tr-TR").translate(TURKISH_CIRCUMFLEX)
	return tuple((TURKISH_LETTER_RANK.get(letter, len(TURKISH_ALPHABET)), ord(letter)) for letter in folded)


def _clean_place_name(raw_place: object) -> str:
	if not isinstance(raw_place, str):
		raise ValueError("The place name must be text.")
	return unicodedata.normalize("NFC", raw_place.strip())


def _same_place_name(first_place: str | None, second_place: str | None) -> bool:
	if not first_place or not second_place:
		return not first_place and not second_place
	return fold_search_text(first_place, "tr-TR") == fold_search_text(second_place, "tr-TR")


def _match_catalogue_entry(candidate: str, choices: Sequence[str]) -> str | None:
	cleaned = _clean_place_name(candidate)
	if not cleaned:
		return None
	folded = fold_search_text(cleaned, "tr-TR")
	for choice in choices:
		if fold_search_text(choice, "tr-TR") == folded:
			return choice
	return None


@dataclass(frozen=True, slots=True)
class ProvinceDistrictState:
	"""Linked province, loaded district options and active district choice (CC-161)."""

	province: str | None
	districts: tuple[str, ...]
	district: str | None = None

	@property
	def choices(self) -> tuple[dict[str, str], ...]:
		return tuple({"value": district_name, "label": district_name} for district_name in self.districts)

	def can_select(self, candidate_district: object) -> bool:
		if not isinstance(candidate_district, str) or not candidate_district.strip():
			return False
		return _match_catalogue_entry(candidate_district, self.districts) is not None


class AddressCatalogueProvider(Protocol):
	"""Service that reads enabled districts of a province from the local address catalogue."""

	def districts_for(self, province: str, *, user: str | None = None) -> Sequence[str]: ...


class SiteAddressCatalogueProvider:
	"""Read enabled province and district pairs from the current site's installed catalogue (CC-161)."""

	def __init__(
		self,
		doctype: str = DEFAULT_DISTRICT_CATALOGUE_DOCTYPE,
		*,
		app_name: str = DEFAULT_DISTRICT_CATALOGUE_APP,
	) -> None:
		if not isinstance(doctype, str) or not doctype.strip():
			raise TypeError("SiteAddressCatalogueProvider doctype must be a non-empty string.")
		if not isinstance(app_name, str) or not app_name.strip():
			raise TypeError("SiteAddressCatalogueProvider app_name must be a non-empty string.")
		self._doctype = doctype.strip()
		self._app_name = app_name.strip()

	def _is_module_closed(self) -> bool:
		closed = frappe.conf.get("closed_app_modules") if hasattr(frappe, "conf") else None
		return isinstance(closed, list) and self._app_name in closed

	def has_catalogue_doctype(self) -> bool:
		if self._is_module_closed():
			return False
		db = getattr(frappe, "db", None)
		if db is None or not hasattr(db, "exists"):
			return False
		return bool(db.exists("DocType", self._doctype))

	def is_catalogue_ready(self) -> bool:
		if not self.has_catalogue_doctype():
			return False
		return bool(frappe.db.exists(self._doctype, {"enabled": 1}))

	def districts_for(self, province: str, *, user: str | None = None) -> tuple[str, ...]:
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return ()
		active_user = user or getattr(getattr(frappe, "session", None), "user", None)
		if not active_user or active_user == "Guest":
			raise frappe.PermissionError(frappe._("Permission denied"))
		if not self.has_catalogue_doctype():
			return ()
		if not frappe.has_permission(self._doctype, "read", user=active_user):
			raise frappe.PermissionError(frappe._("Permission denied"))
		rows = frappe.get_list(
			self._doctype,
			filters={"province": cleaned_province, "enabled": 1},
			fields=["province", "district"],
			order_by="district asc, name asc",
			limit_page_length=MAX_ADDRESS_CATALOGUE_ROWS,
			user=active_user,
		)
		districts: list[str] = []
		seen_folded: set[str] = set()
		for row in rows:
			row_province = row.get("province") if isinstance(row, Mapping) else getattr(row, "province", None)
			row_district = row.get("district") if isinstance(row, Mapping) else getattr(row, "district", None)
			if not isinstance(row_province, str) or not isinstance(row_district, str):
				continue
			if not _same_place_name(row_province.strip(), cleaned_province):
				continue
			cleaned_district = _clean_place_name(row_district)
			if not cleaned_district:
				continue
			folded_district = fold_search_text(cleaned_district, "tr-TR")
			if folded_district in seen_folded:
				continue
			seen_folded.add(folded_district)
			districts.append(cleaned_district)
		districts.sort(key=_turkish_sort_key)
		return tuple(districts)


class ProvinceDistrictSelector:
	"""Link province and district selection using a constructor-injected catalogue provider (CC-161)."""

	def __init__(self, catalogue_provider: AddressCatalogueProvider | None = None) -> None:
		if catalogue_provider is not None and not callable(
			getattr(catalogue_provider, "districts_for", None)
		):
			raise TypeError(
				"ProvinceDistrictSelector needs a catalogue_provider with a districts_for() method."
			)
		self._catalogue_provider = (
			SiteAddressCatalogueProvider() if catalogue_provider is None else catalogue_provider
		)
		self._custom_provider = catalogue_provider is not None

	def is_catalogue_active(self) -> bool:
		ready_check = getattr(self._catalogue_provider, "is_catalogue_ready", None)
		if callable(ready_check):
			return bool(ready_check())
		return self._custom_provider

	def districts_for(self, province: object, *, user: str | None = None) -> tuple[str, ...]:
		if province is None:
			return ()
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return ()
		raw_districts = self._catalogue_provider.districts_for(cleaned_province, user=user)
		districts: list[str] = []
		seen_folded: set[str] = set()
		for entry in raw_districts:
			cleaned_district = _clean_place_name(entry)
			if not cleaned_district:
				continue
			folded_district = fold_search_text(cleaned_district, "tr-TR")
			if folded_district in seen_folded:
				continue
			seen_folded.add(folded_district)
			districts.append(cleaned_district)
		districts.sort(key=_turkish_sort_key)
		return tuple(districts)

	def change_province(
		self,
		province: object,
		*,
		previous: ProvinceDistrictState | None = None,
		user: str | None = None,
	) -> ProvinceDistrictState:
		if previous is not None and not isinstance(previous, ProvinceDistrictState):
			raise TypeError("previous must be a ProvinceDistrictState or None.")
		if province is None:
			return ProvinceDistrictState(province=None, districts=(), district=None)
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return ProvinceDistrictState(province=None, districts=(), district=None)
		loaded_districts = self.districts_for(cleaned_province, user=user)
		retained_district = None
		if (
			previous is not None
			and previous.province is not None
			and _same_place_name(previous.province, cleaned_province)
			and previous.district
		):
			retained_district = _match_catalogue_entry(previous.district, loaded_districts)
		return ProvinceDistrictState(
			province=cleaned_province,
			districts=loaded_districts,
			district=retained_district,
		)

	def select_district(
		self,
		current: ProvinceDistrictState | str,
		district: object,
		*,
		user: str | None = None,
	) -> ProvinceDistrictState:
		if isinstance(current, ProvinceDistrictState):
			state = current
		elif isinstance(current, str):
			state = self.change_province(current, user=user)
		else:
			raise TypeError("current must be a ProvinceDistrictState or a province name.")
		if not state.province:
			raise ValueError("Select a province before choosing a district.")
		cleaned_district = _clean_place_name(district)
		if not cleaned_district:
			raise ValueError("The district name must not be empty.")
		matched_district = _match_catalogue_entry(cleaned_district, state.districts)
		if matched_district is None:
			raise ValueError("The selected district does not belong to the selected province.")
		return ProvinceDistrictState(
			province=state.province,
			districts=state.districts,
			district=matched_district,
		)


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


def fold_search_text(raw_text, language_tag: str = "tr-TR") -> str:
	"""Search form of a text: small letters by the language's case rule (CC-158).

	In Turkish the dotted capital I becomes i and the dotless capital I becomes the dotless i. A
	language without its own rule uses the Unicode default. Composed and decomposed forms of a letter give the same result.
	"""
	if not isinstance(raw_text, str):
		raise ValueError("The search text must be text.")
	parsed = parse_language_tag(language_tag)
	rule = SEARCH_CASE_RULES.get(parsed[1], {}) if parsed else {}
	text = unicodedata.normalize("NFC", raw_text)
	for capital, small in rule.items():
		text = text.replace(capital, small)
	return unicodedata.normalize("NFC", text.casefold())


def search_text_matches(query, title, language_tag: str = "tr-TR") -> bool:
	"""True when the query is found in the title. Both texts pass the same case rule (CC-158)."""
	return fold_search_text(query, language_tag).strip() in fold_search_text(title, language_tag)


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
