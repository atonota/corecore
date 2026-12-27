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
- The interface language comes from `User.language`, then from `System Settings.language`.
- The time zone comes from `User.time_zone`, then from the site time zone.

The script of the language gives `text_direction` (CC-P275). The user's country, then the language
region, gives `trend_colors` and the default `density_hint`.

A stored instant stays in UTC. `show_instant` adds its wall time in the user's time zone (CC-157).

Labels shown to a user are translated into the user's language, then the company's language
(CC-159). A label without a translation shows its readable source title, never a raw key.
"""

import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import frappe

from platform_core.market_gate import open_markets
from platform_core.text_direction import text_direction
from platform_core.sdk.search import SearchAnalyzer, TurkishStemmer, WordSegmenter
from platform_core.time_values import instant_payload

# Decision 44: British English when the user and the tenant have no language.
DEFAULT_LANGUAGE_TAG = "en-GB"
# Currency of a market. A market without a row gives no currency.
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

TENANT = "__default"
BASE_LANGUAGE_TAG = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|[0-9]{3}))?$")
TIME_ZONE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")
CURRENCY = re.compile(r"^[A-Z]{3}$")
COUNTRY = re.compile(r"^[A-Z]{2}$")
# Group mark and decimal mark of a language (CC-155). A language without a row is rejected.
NUMBER_MARKS = {"tr": (".", ",")}
# Regions whose numbers put a comma before the decimals, as in CLDR (CC-P276). Others use a dot.
COMMA_DECIMAL_REGIONS = frozenset(
	(
		"AD AL AM AO AR AT AZ BA BE BG BO BR BY CL CM CO CR CV CY CZ DE DK DZ EC EE ES "
		"FI FO FR GE GL GR HR HU ID IS IT KZ LT LU LV MA MD ME MK MZ NL NO PL PT PY RO "
		"RS RU SE SI SK SM SN TN TR UA UY UZ VE VN XK ZA"
	).split()
)
# Country names that a site may store instead of the two-letter code (CC-162).
COUNTRY_NAMES = {"Türkiye": "TR", "Turkey": "TR"}
# Sign and minor-unit digits of a currency (CC-156). A code without a row is refused.
# An unknown code is never shown as lira.
CURRENCY_SIGNS = {"TRY": ("₺", 2), "EUR": ("€", 2), "GBP": ("£", 2)}
# Order of day, month and year in a written date, and the mark between them (CC-160).
DATE_FORMATS = {"tr": ("dmy", ".")}
# Source text is written in British English, so an English reader sees the source (Decision 44).
SOURCE_LANGUAGE = "en"
# A translation key such as "platform_core.label.due_date". A readable title has spaces or capitals.
TRANSLATION_KEY = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")
# Capital letters whose small letter differs from the Unicode default in a language (CC-158).
# Turkish and Azerbaijani pair the dotted capital I with i and the dotless capital I with the dotless i.
DOTTED_I_CASE = {"İ": "i", "I": "\u0131"}
SEARCH_CASE_RULES = {"tr": DOTTED_I_CASE, "az": DOTTED_I_CASE}
TURKISH_ALPHABET = "0123456789abcçdefgğh\u0131ijklmnoöpqrsştuüvwxyz"
TURKISH_LETTER_RANK = {letter: rank for rank, letter in enumerate(TURKISH_ALPHABET)}
TURKISH_CIRCUMFLEX = str.maketrans({"â": "a", "î": "i", "û": "u"})
ALPHABET_RANKS = {
	"tr": TURKISH_LETTER_RANK,
	"az": {letter: rank for rank, letter in enumerate("0123456789abcçdeəfgğhx\u0131ijkqlmnoöprsştuüvyz")},
	"sv": {letter: rank for rank, letter in enumerate("0123456789abcdefghijklmnopqrstuvwxyzåäö")},
}
DEFAULT_DISTRICT_CATALOGUE_DOCTYPE = "TRL District"
DEFAULT_DISTRICT_CATALOGUE_APP = "tr_localization"
ADDRESS_CATALOGUE_READY_KEY = "trl_address_catalogue_ready"
MAX_ADDRESS_CATALOGUE_ROWS = 2000


def _base_language(language_tag: str) -> str:
	parsed = parse_language_tag(language_tag)
	return parsed[1] if parsed else ""


def upper(text: str, language_tag: str) -> str:
	"""Apply Turkic dotted I before Unicode uppercasing."""
	if _base_language(language_tag) in SEARCH_CASE_RULES:
		text = unicodedata.normalize("NFC", text).replace("i", "İ")
	return text.upper()


def lower(text: str, language_tag: str) -> str:
	"""Lowercase the whole word to preserve contextual forms such as final sigma."""
	rule = SEARCH_CASE_RULES.get(_base_language(language_tag))
	if rule:
		text = unicodedata.normalize("NFC", text).translate(str.maketrans(rule))
	return text.lower()


def collation_key(text: str, language_tag: str) -> tuple:
	"""Use dictionary order for German and distinct letter ranks for local alphabets."""
	language = _base_language(language_tag)
	text = unicodedata.normalize("NFC", text)
	if language == "de":
		folded = text.casefold()
		base = "".join(c for c in unicodedata.normalize("NFD", folded) if not unicodedata.combining(c))
		return base, folded
	if ranks := ALPHABET_RANKS.get(language):
		folded = fold_search_text(text, language_tag)
		if language == "tr":
			folded = folded.translate(TURKISH_CIRCUMFLEX)
		return tuple((ranks.get(letter, len(ranks)), ord(letter)) for letter in folded)
	return (text,)


def _turkish_sort_key(place_name: str) -> tuple[tuple[int, int], ...]:
	return collation_key(place_name, "tr")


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

	def _site_conf(self):
		site_conf = getattr(frappe, "conf", None)
		if hasattr(site_conf, "get"):
			return site_conf
		local_ctx = getattr(frappe, "local", None)
		local_conf = getattr(local_ctx, "conf", None)
		return local_conf if hasattr(local_conf, "get") else None

	def _is_module_closed(self) -> bool:
		site_conf = self._site_conf()
		closed = site_conf.get("closed_app_modules") if site_conf is not None else None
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
		site_conf = self._site_conf()
		if self._doctype == DEFAULT_DISTRICT_CATALOGUE_DOCTYPE and (
			site_conf is None or site_conf.get(ADDRESS_CATALOGUE_READY_KEY) is not True
		):
			return False
		return bool(frappe.db.exists(self._doctype, {"enabled": 1}))

	@staticmethod
	def _collect_matching_rows(
		rows: Sequence[Any], cleaned_province: str
	) -> tuple[str | None, tuple[str, ...]]:
		canonical_province: str | None = None
		districts: list[str] = []
		seen_folded: set[str] = set()
		for row in rows:
			row_province = row.get("province") if isinstance(row, Mapping) else getattr(row, "province", None)
			row_district = row.get("district") if isinstance(row, Mapping) else getattr(row, "district", None)
			if not isinstance(row_province, str) or not isinstance(row_district, str):
				continue
			cleaned_row_province = _clean_place_name(row_province)
			if not _same_place_name(cleaned_row_province, cleaned_province):
				continue
			cleaned_district = _clean_place_name(row_district)
			if not cleaned_district:
				continue
			if canonical_province is None:
				canonical_province = cleaned_row_province
			folded_district = fold_search_text(cleaned_district, "tr-TR")
			if folded_district in seen_folded:
				continue
			seen_folded.add(folded_district)
			districts.append(cleaned_district)
		districts.sort(key=_turkish_sort_key)
		return canonical_province, tuple(districts)

	def resolve_province_districts(
		self, province: str, *, user: str | None = None
	) -> tuple[str | None, tuple[str, ...]]:
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return None, ()
		active_user = user or getattr(getattr(frappe, "session", None), "user", None)
		if not active_user or active_user == "Guest":
			raise frappe.PermissionError(frappe._("Permission denied"))
		if not self.has_catalogue_doctype():
			return None, ()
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
		canonical_province, districts = self._collect_matching_rows(rows, cleaned_province)
		if not districts:
			fallback_rows = frappe.get_list(
				self._doctype,
				filters={"enabled": 1},
				fields=["province", "district"],
				order_by="district asc, name asc",
				limit_page_length=MAX_ADDRESS_CATALOGUE_ROWS,
				user=active_user,
			)
			canonical_province, districts = self._collect_matching_rows(fallback_rows, cleaned_province)
		return canonical_province, districts

	def districts_for(self, province: str, *, user: str | None = None) -> tuple[str, ...]:
		return self.resolve_province_districts(province, user=user)[1]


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

	@staticmethod
	def _normalise_districts(raw_districts: Sequence[str]) -> tuple[str, ...]:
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

	def districts_for(self, province: object, *, user: str | None = None) -> tuple[str, ...]:
		if province is None:
			return ()
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return ()
		raw_districts = self._catalogue_provider.districts_for(cleaned_province, user=user)
		return self._normalise_districts(raw_districts)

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
		resolver = getattr(self._catalogue_provider, "resolve_province_districts", None)
		if callable(resolver):
			canonical_province, raw_districts = resolver(cleaned_province, user=user)
			resolved_province = canonical_province or cleaned_province
			loaded_districts = self._normalise_districts(raw_districts)
		else:
			resolved_province = cleaned_province
			loaded_districts = self.districts_for(cleaned_province, user=user)
		retained_district = None
		if (
			previous is not None
			and previous.province is not None
			and _same_place_name(previous.province, resolved_province)
			and previous.district
		):
			retained_district = _match_catalogue_entry(previous.district, loaded_districts)
		return ProvinceDistrictState(
			province=resolved_province,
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


SENSITIVITY_CONFIG_KEY = "shell_field_sensitivity"
SENSITIVITY_HOOK_NAME = "shell_field_sensitivity"
DEFAULT_VISIBLE_TAIL_DIGITS = 2
MAX_VISIBLE_TAIL_DIGITS = 4
AUTONAME_FIELD_PART = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
SENSITIVITY_RULE_KEYS = frozenset(
	{"visible_tail_digits", "unmasked_roles", "mask_in_export", "export_tail_digits"}
)


@dataclass(frozen=True, slots=True)
class FieldSensitivityRule:
	"""Sensitivity rule for one DocType field in interactive views and exports (CC-164)."""

	visible_tail_digits: int = DEFAULT_VISIBLE_TAIL_DIGITS
	unmasked_roles: frozenset[str] = frozenset()
	mask_in_export: bool = True
	export_tail_digits: int | None = None

	def __post_init__(self) -> None:
		if type(self.visible_tail_digits) is not int or not (
			0 <= self.visible_tail_digits <= MAX_VISIBLE_TAIL_DIGITS
		):
			raise ValueError("visible_tail_digits must be an integer between 0 and 4.")
		if not isinstance(self.unmasked_roles, frozenset) or not all(
			isinstance(role_name, str) and role_name.strip() for role_name in self.unmasked_roles
		):
			raise ValueError("unmasked_roles must be a frozenset of non-empty role names.")
		if type(self.mask_in_export) is not bool:
			raise ValueError("mask_in_export must be a boolean.")
		if self.export_tail_digits is not None and (
			type(self.export_tail_digits) is not int
			or not (0 <= self.export_tail_digits <= self.visible_tail_digits)
		):
			raise ValueError("export_tail_digits must be between 0 and visible_tail_digits.")

	def effective_export_tail_digits(self) -> int:
		return self.visible_tail_digits if self.export_tail_digits is None else self.export_tail_digits


CLOSED_SENSITIVITY_RULE = FieldSensitivityRule(visible_tail_digits=0)


class FieldSensitivityPolicy(Protocol):
	"""Service that resolves the sensitivity rule of a DocType field."""

	def rule_for(self, doctype: str, fieldname: str) -> FieldSensitivityRule | None: ...


class RoleReader(Protocol):
	"""Service that returns the effective server roles of a user on the current site."""

	def roles_for(self, user: str) -> frozenset[str]: ...


class SessionRoleReader:
	"""Read the effective roles of a user on the current company site."""

	def __init__(self, roles_loader: Callable[[str], Iterable[str]] | None = None) -> None:
		if roles_loader is not None and not callable(roles_loader):
			raise TypeError("SessionRoleReader roles_loader must be callable.")
		self._roles_loader = roles_loader

	def roles_for(self, user: str) -> frozenset[str]:
		if not isinstance(user, str) or not user.strip() or user == "Guest":
			return frozenset()
		loader = self._roles_loader or getattr(frappe, "get_roles", None)
		if not callable(loader):
			return frozenset()
		loaded_roles = loader(user) or ()
		return frozenset(
			role_name for role_name in loaded_roles if isinstance(role_name, str) and role_name.strip()
		)


def _parse_sensitivity_spec(field_spec: object) -> FieldSensitivityRule | None:
	if field_spec is False or field_spec is None:
		return None
	if field_spec is True:
		return FieldSensitivityRule()
	if isinstance(field_spec, FieldSensitivityRule):
		return field_spec
	if type(field_spec) is int:
		if 0 <= field_spec <= MAX_VISIBLE_TAIL_DIGITS:
			return FieldSensitivityRule(visible_tail_digits=field_spec)
		return CLOSED_SENSITIVITY_RULE
	if isinstance(field_spec, Mapping):
		if set(field_spec) - SENSITIVITY_RULE_KEYS:
			return CLOSED_SENSITIVITY_RULE
		tail_digits = field_spec.get("visible_tail_digits", DEFAULT_VISIBLE_TAIL_DIGITS)
		raw_roles = field_spec.get("unmasked_roles", ())
		mask_export = field_spec.get("mask_in_export", True)
		export_digits = field_spec.get("export_tail_digits", None)
		if not isinstance(raw_roles, (list, tuple, set, frozenset)) or not all(
			isinstance(role_name, str) and role_name.strip() for role_name in raw_roles
		):
			return CLOSED_SENSITIVITY_RULE
		try:
			return FieldSensitivityRule(
				visible_tail_digits=tail_digits,
				unmasked_roles=frozenset(raw_roles),
				mask_in_export=mask_export,
				export_tail_digits=export_digits,
			)
		except ValueError:
			return CLOSED_SENSITIVITY_RULE
	return CLOSED_SENSITIVITY_RULE


def _resolve_doctype_entry(
	doctype_policy: object, fieldname: str
) -> tuple[bool, FieldSensitivityRule | None]:
	if isinstance(doctype_policy, (list, tuple, set, frozenset)):
		if not all(isinstance(entry_name, str) and entry_name for entry_name in doctype_policy):
			return True, CLOSED_SENSITIVITY_RULE
		if fieldname in doctype_policy:
			return True, FieldSensitivityRule()
		return False, None
	if isinstance(doctype_policy, Mapping):
		if fieldname not in doctype_policy:
			return False, None
		return True, _parse_sensitivity_spec(doctype_policy[fieldname])
	return True, CLOSED_SENSITIVITY_RULE


def _resolve_policy_mapping(
	policy_map: Mapping[str, Any], doctype: str, fieldname: str
) -> tuple[bool, FieldSensitivityRule | None]:
	if not isinstance(doctype, str) or not doctype or not isinstance(fieldname, str) or not fieldname:
		return False, None
	if doctype in policy_map:
		matched, resolved_rule = _resolve_doctype_entry(policy_map[doctype], fieldname)
		if matched:
			return True, resolved_rule
	if "*" in policy_map:
		return _resolve_doctype_entry(policy_map["*"], fieldname)
	return False, None


class StaticFieldSensitivityPolicy:
	"""In-memory field sensitivity policy built from a static rule mapping (CC-164)."""

	def __init__(self, rules: Mapping[str, Any]) -> None:
		if not isinstance(rules, Mapping):
			raise TypeError("StaticFieldSensitivityPolicy rules must be a mapping.")
		self._rules = dict(rules)

	def rule_for(self, doctype: str, fieldname: str) -> FieldSensitivityRule | None:
		return _resolve_policy_mapping(self._rules, doctype, fieldname)[1]


class SiteFieldSensitivityPolicy:
	"""Read field sensitivity rules from site settings and enabled site modules (CC-164)."""

	def __init__(self, config_reader: Callable[[], Any] | None = None) -> None:
		if config_reader is not None and not callable(config_reader):
			raise TypeError("SiteFieldSensitivityPolicy config_reader must be callable.")
		self._config_reader = config_reader

	def _read_site_policy(self) -> Any:
		if self._config_reader is not None:
			return self._config_reader()
		site_conf = getattr(frappe, "conf", None)
		if hasattr(site_conf, "get"):
			return site_conf.get(SENSITIVITY_CONFIG_KEY)
		return None

	def _read_enabled_module_policies(self) -> list[Mapping[str, Any]]:
		if self._config_reader is not None:
			return []
		site_conf = getattr(frappe, "conf", None)
		enabled_apps = site_conf.get("sdk_enabled_apps") if hasattr(site_conf, "get") else None
		if not isinstance(enabled_apps, list) or not enabled_apps:
			return []
		get_installed = getattr(frappe, "get_installed_apps", None)
		get_hooks = getattr(frappe, "get_hooks", None)
		if not callable(get_installed) or not callable(get_hooks):
			return []
		active_apps = sorted(
			app_name
			for app_name in (set(get_installed() or ()) & set(enabled_apps))
			if isinstance(app_name, str) and app_name
		)
		hook_maps: list[Mapping[str, Any]] = []
		for app_name in active_apps:
			declared = get_hooks(SENSITIVITY_HOOK_NAME, app_name=app_name)
			if isinstance(declared, Mapping):
				hook_maps.append(declared)
			elif isinstance(declared, (list, tuple)):
				hook_maps.extend(entry for entry in declared if isinstance(entry, Mapping))
		return hook_maps

	def rule_for(self, doctype: str, fieldname: str) -> FieldSensitivityRule | None:
		if not isinstance(doctype, str) or not doctype or not isinstance(fieldname, str) or not fieldname:
			return None
		site_policy = self._read_site_policy()
		if site_policy is not None:
			if not isinstance(site_policy, Mapping):
				return CLOSED_SENSITIVITY_RULE
			matched, site_rule = _resolve_policy_mapping(site_policy, doctype, fieldname)
			if matched:
				return site_rule
		for module_policy in self._read_enabled_module_policies():
			matched, module_rule = _resolve_policy_mapping(module_policy, doctype, fieldname)
			if matched:
				return module_rule
		return None


class IdentityTailFormatter:
	"""Format sensitive identity text so only permitted trailing digits stay visible (CC-164)."""

	def __init__(self, mask_char: str = "*") -> None:
		if (
			not isinstance(mask_char, str)
			or len(mask_char) != 1
			or mask_char.isalnum()
			or mask_char.isspace()
		):
			raise ValueError("mask_char must be one non-alphanumeric symbol.")
		self._mask_char = mask_char

	@property
	def mask_char(self) -> str:
		return self._mask_char

	def has_mask(self, candidate: object) -> bool:
		return isinstance(candidate, str) and self._mask_char in candidate

	def mask(self, raw_identity: object, visible_tail_digits: int = DEFAULT_VISIBLE_TAIL_DIGITS) -> object:
		if type(visible_tail_digits) is not int or not (0 <= visible_tail_digits <= MAX_VISIBLE_TAIL_DIGITS):
			raise ValueError("visible_tail_digits must be an integer between 0 and 4.")
		if raw_identity is None:
			return None
		if isinstance(raw_identity, bool):
			return self._mask_char * 4
		trimmed = str(raw_identity).strip()
		if not trimmed:
			return ""
		alnum_chars = [character for character in trimmed if character.isalnum()]
		if not alnum_chars:
			return self._mask_char * len(trimmed)
		if visible_tail_digits == 0 or len(alnum_chars) <= visible_tail_digits:
			return self._mask_char * len(alnum_chars)
		hidden_length = len(alnum_chars) - visible_tail_digits
		tail = "".join(alnum_chars[-visible_tail_digits:])
		return (self._mask_char * hidden_length) + tail


def autoname_source_fields(autoname: str | None) -> tuple[str, list[str]]:
	"""Extract the naming mode and referenced DocType field names from an autoname string."""
	cleaned_rule = (autoname or "").strip()
	if cleaned_rule.startswith("field:"):
		source_field = cleaned_rule.removeprefix("field:").strip()
		return ("field", [source_field]) if source_field else ("", [])
	if cleaned_rule.startswith("format:"):
		return ("format", AUTONAME_FIELD_PART.findall(cleaned_rule))
	return ("", [])


class IdentityViewMasker:
	"""Mask sensitive identity fields in views and exports using constructor-injected services (CC-164)."""

	def __init__(
		self,
		policy: FieldSensitivityPolicy | None = None,
		role_reader: RoleReader | None = None,
		formatter: IdentityTailFormatter | None = None,
	) -> None:
		if policy is not None and not callable(getattr(policy, "rule_for", None)):
			raise TypeError("IdentityViewMasker requires a policy with rule_for(doctype, fieldname).")
		if role_reader is not None and not callable(getattr(role_reader, "roles_for", None)):
			raise TypeError("IdentityViewMasker requires a role_reader with roles_for(user).")
		if formatter is not None and not callable(getattr(formatter, "mask", None)):
			raise TypeError("IdentityViewMasker requires a formatter with mask(raw_identity, digits).")
		self._policy = SiteFieldSensitivityPolicy() if policy is None else policy
		self._role_reader = SessionRoleReader() if role_reader is None else role_reader
		self._formatter = IdentityTailFormatter() if formatter is None else formatter

	def rule_for(self, doctype: str, fieldname: str) -> FieldSensitivityRule | None:
		return self._policy.rule_for(doctype, fieldname)

	def is_masked_placeholder(self, candidate: object) -> bool:
		return self._formatter.has_mask(candidate)

	def should_mask_in_view(self, doctype: str, fieldname: str, user: str) -> bool:
		rule = self.rule_for(doctype, fieldname)
		if rule is None:
			return False
		if not isinstance(user, str) or not user.strip() or user == "Guest":
			return True
		if user == "Administrator":
			return False
		if not rule.unmasked_roles:
			return True
		return not bool(rule.unmasked_roles & self._role_reader.roles_for(user))

	def should_mask_in_export(self, doctype: str, fieldname: str, user: str) -> bool:
		rule = self.rule_for(doctype, fieldname)
		if rule is None:
			return False
		if rule.mask_in_export:
			return True
		return self.should_mask_in_view(doctype, fieldname, user)

	def mask_field_for_view(self, doctype: str, fieldname: str, raw_cell: object, user: str) -> object:
		rule = self.rule_for(doctype, fieldname)
		if rule is None or not self.should_mask_in_view(doctype, fieldname, user):
			return raw_cell
		return self._formatter.mask(raw_cell, rule.visible_tail_digits)

	def mask_field_for_export(self, doctype: str, fieldname: str, raw_cell: object, user: str) -> object:
		rule = self.rule_for(doctype, fieldname)
		if rule is None or not self.should_mask_in_export(doctype, fieldname, user):
			return raw_cell
		return self._formatter.mask(raw_cell, rule.effective_export_tail_digits())

	def masked_fields_for_view(self, doctype: str, fieldnames: Iterable[str], user: str) -> set[str]:
		return {name for name in fieldnames if self.should_mask_in_view(doctype, name, user)}

	def masked_fields_for_export(self, doctype: str, fieldnames: Iterable[str], user: str) -> set[str]:
		return {name for name in fieldnames if self.should_mask_in_export(doctype, name, user)}

	def name_exposes_masked_view_field(self, doctype: str, autoname: str | None, user: str) -> bool:
		_rule_kind, parts = autoname_source_fields(autoname)
		return any(self.should_mask_in_view(doctype, part, user) for part in parts)

	def mask_row_for_view(
		self,
		doctype: str,
		row_record: Mapping[str, Any],
		user: str,
		*,
		autoname: str | None = None,
	) -> dict[str, Any]:
		masked_row = {
			fieldname: self.mask_field_for_view(doctype, fieldname, cell_entry, user)
			for fieldname, cell_entry in row_record.items()
		}
		if "name" in masked_row:
			rule_kind, parts = autoname_source_fields(autoname)
			if rule_kind == "field" and len(parts) == 1 and self.should_mask_in_view(doctype, parts[0], user):
				masked_row["name"] = self.mask_field_for_view(doctype, parts[0], masked_row["name"], user)
			elif rule_kind == "format" and any(
				self.should_mask_in_view(doctype, part, user) for part in parts
			):
				masked_row["name"] = self._formatter.mask(masked_row["name"], 0)
		return type(row_record)(masked_row) if isinstance(row_record, dict) else masked_row


def mask_identity_for_view(
	raw_identity: object, visible_tail_digits: int = DEFAULT_VISIBLE_TAIL_DIGITS
) -> object:
	"""Mask an identity text so only `visible_tail_digits` trailing characters remain visible (CC-164)."""
	return IdentityTailFormatter().mask(raw_identity, visible_tail_digits)


@dataclass(frozen=True, slots=True)
class StandardizedPhoneNumber:
	"""Canonical E.164 stored value kept separate from local and international display text (CC-162, CC-P266)."""

	region: str
	country_code: str
	national_number: str
	standard: str
	display: str
	local_display: str = ""
	international_display: str = ""

	def __post_init__(self) -> None:
		if not self.international_display and self.display:
			object.__setattr__(self, "international_display", self.display)
		if not self.display and self.international_display:
			object.__setattr__(self, "display", self.international_display)


E164_PHONE = re.compile(r"^\+[1-9][0-9]{1,14}$", re.ASCII)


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

	def _group_national_digits(self, national_number: str) -> list[str]:
		parts: list[str] = []
		cursor = 0
		for width in self.display_groups:
			parts.append(national_number[cursor : cursor + width])
			cursor += width
		if cursor < len(national_number):
			parts.append(national_number[cursor:])
		return parts

	def format_local_display(self, national_number: str) -> str:
		parts = self._group_national_digits(national_number)
		if not parts:
			return self.trunk_prefix
		first_group = f"{self.trunk_prefix}{parts[0]}"
		return " ".join([first_group, *parts[1:]])

	def format_international_display(self, national_number: str) -> str:
		parts = self._group_national_digits(national_number)
		return f"+{self.country_code} " + " ".join(parts)

	def format_display(self, national_number: str) -> str:
		return self.format_international_display(national_number)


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
_DEFAULT_PHONE_PROVIDER = object()


class RegionReader(Protocol):
	"""Service that resolves the phone region of a session or tenant."""

	def region_for(self, user: str | None = None) -> str | None: ...


class PhoneNumberProvider(Protocol):
	"""Service that parses and validates phone numbers for countries outside static rules (CC-P266)."""

	def parse(self, raw_phone: str, region: str | None = None) -> StandardizedPhoneNumber: ...


def _resolve_country_setting(db: Any, raw_country: object) -> str | None:
	if not isinstance(raw_country, str) or not raw_country.strip():
		return None
	cleaned_country = raw_country.strip()
	if cleaned_country in COUNTRY_NAMES:
		return COUNTRY_NAMES[cleaned_country]
	if country_code := _code(cleaned_country, COUNTRY):
		return country_code
	if db is not None and hasattr(db, "get_value"):
		return _code(db.get_value("Country", cleaned_country, "code"), COUNTRY)
	return None


class SessionRegionReader:
	"""Read the active phone region from user and tenant settings without coupling to UI language."""

	def region_for(self, user: str | None = None) -> str | None:
		active_user = user or getattr(getattr(frappe, "session", None), "user", None)
		db = getattr(frappe, "db", None)
		if db is not None and hasattr(db, "get_default"):
			if active_user:
				if user_country_code := _resolve_country_setting(db, db.get_default("country", active_user)):
					return user_country_code
				if user_market := _code(db.get_default("market", active_user), COUNTRY):
					return user_market
			if billing_country := _resolve_country_setting(db, db.get_default("billing_country")):
				return billing_country
			if tenant_market := _code(db.get_default("market", TENANT), COUNTRY):
				return tenant_market
		if db is not None:
			raw_country = (
				db.get_single_value("System Settings", "country") if hasattr(db, "get_single_value") else None
			)
			if not raw_country and hasattr(db, "get_default"):
				raw_country = db.get_default("country")
			if resolved_country := _resolve_country_setting(db, raw_country):
				return resolved_country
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


class PhonenumbersProvider:
	"""Multi-country phone provider backed by Frappe 16's installed `phonenumbers` library (CC-P266)."""

	def __init__(self, backend: Any | None = None) -> None:
		if backend is not None and not callable(getattr(backend, "parse", None)):
			raise TypeError("PhonenumbersProvider needs a backend with a parse() function.")
		self._backend = backend

	def _load_backend(self) -> Any:
		if self._backend is not None:
			return self._backend
		try:
			import phonenumbers as phonenumbers_backend
		except ModuleNotFoundError as error:
			raise ValueError("No phone rule for this region.") from error
		return phonenumbers_backend

	def parse(self, raw_phone: str, region: str | None = None) -> StandardizedPhoneNumber:
		region_code = _resolve_phone_region(region)
		has_plus, digits = _extract_phone_digits(raw_phone)
		if not has_plus and region_code is None:
			raise ValueError("No phone rule for this region.")
		backend = self._load_backend()
		supported = getattr(backend, "supported_regions", None)
		if not has_plus and callable(supported) and region_code not in supported():
			raise ValueError("No phone rule for this region.")
		candidate = f"+{digits}" if has_plus else digits
		parse_region = None if has_plus else region_code
		parse_error = getattr(backend, "NumberParseException", ValueError)
		try:
			parsed_number = backend.parse(candidate, parse_region)
		except parse_error as error:
			raise ValueError("The phone number could not be parsed for this region.") from error
		if not backend.is_valid_number(parsed_number):
			raise ValueError("The phone number is incomplete or invalid for this region.")
		formats = backend.PhoneNumberFormat
		e164_number = backend.format_number(parsed_number, formats.E164)
		if not E164_PHONE.fullmatch(e164_number):
			raise ValueError("The phone number is not valid E.164.")
		if has_plus and e164_number != f"+{digits}":
			raise ValueError("The phone number is malformed for international format.")
		valid_for_region = getattr(backend, "is_valid_number_for_region", None)
		if (
			region_code is not None
			and callable(valid_for_region)
			and valid_for_region(parsed_number, region_code)
		):
			number_region = region_code
		else:
			number_region = backend.region_code_for_number(parsed_number)
		if not isinstance(number_region, str) or not COUNTRY.match(number_region):
			raise ValueError("Unsupported phone country code.")
		national_digits = backend.national_significant_number(parsed_number)
		local_text = backend.format_number(parsed_number, formats.NATIONAL)
		international_text = backend.format_number(parsed_number, formats.INTERNATIONAL)
		return StandardizedPhoneNumber(
			region=number_region,
			country_code=str(parsed_number.country_code),
			national_number=national_digits,
			standard=e164_number,
			display=international_text,
			local_display=local_text,
			international_display=international_text,
		)


class PhoneNumberParser:
	"""Parse phone text for an explicit region without inventing missing digits (CC-162, CC-P266)."""

	def __init__(
		self,
		rules: Mapping[str, PhoneRegionRule] | None = None,
		provider: Any = _DEFAULT_PHONE_PROVIDER,
	) -> None:
		if rules is not None and not isinstance(rules, Mapping):
			raise TypeError("PhoneNumberParser rules must be a mapping.")
		if provider is _DEFAULT_PHONE_PROVIDER:
			resolved_provider: PhoneNumberProvider | None = PhonenumbersProvider()
		elif provider is None:
			resolved_provider = None
		elif callable(getattr(provider, "parse", None)):
			resolved_provider = provider
		else:
			raise TypeError("PhoneNumberParser needs a provider with a parse() method.")
		source_rules = PHONE_REGION_RULES if rules is None else rules
		self._rules = dict(source_rules)
		self._by_country_code = {rule.country_code: rule for rule in self._rules.values()}
		self._provider = resolved_provider

	def parse(self, raw_phone: object, region: object = None) -> StandardizedPhoneNumber:
		region_code = _resolve_phone_region(region)
		has_plus, digits = _extract_phone_digits(raw_phone)
		if has_plus:
			matched = self._match_country_code(digits)
			if matched is not None:
				rule, national_digits = matched
				return self._build_from_rule(rule, national_digits)
			if self._provider is None:
				raise ValueError("Unsupported phone country code.")
			return self._parse_with_provider(f"+{digits}", region_code)
		rule = self._rules.get(region_code) if region_code else None
		if rule is None:
			if region_code is None or self._provider is None:
				raise ValueError("No phone rule for this region.")
			return self._parse_with_provider(str(raw_phone), region_code)
		if rule.international_prefix and digits.startswith(rule.international_prefix):
			after_prefix = digits[len(rule.international_prefix) :]
			if not after_prefix:
				raise ValueError("The phone number is incomplete or invalid for this region.")
			matched = self._match_country_code(after_prefix)
			if matched is not None:
				target_rule, national_digits = matched
				return self._build_from_rule(target_rule, national_digits)
			if self._provider is None:
				raise ValueError("Unsupported phone country code.")
			return self._parse_with_provider(f"+{after_prefix}", None)
		if rule.trunk_prefix and digits.startswith(rule.trunk_prefix):
			national_digits = digits[len(rule.trunk_prefix) :]
		else:
			national_digits = digits
		return self._build_from_rule(rule, national_digits)

	def _match_country_code(self, digits: str) -> tuple[PhoneRegionRule, str] | None:
		for code, rule in self._by_country_code.items():
			if digits.startswith(code):
				return rule, digits[len(code) :]
		return None

	@staticmethod
	def _build_from_rule(rule: PhoneRegionRule, national_digits: str) -> StandardizedPhoneNumber:
		if len(national_digits) != rule.national_length or not rule.national_pattern.fullmatch(
			national_digits
		):
			raise ValueError("The phone number is incomplete or invalid for this region.")
		e164_number = f"+{rule.country_code}{national_digits}"
		if not E164_PHONE.fullmatch(e164_number):
			raise ValueError("The phone number is not valid E.164.")
		local_text = rule.format_local_display(national_digits)
		international_text = rule.format_international_display(national_digits)
		return StandardizedPhoneNumber(
			region=rule.region,
			country_code=rule.country_code,
			national_number=national_digits,
			standard=e164_number,
			display=international_text,
			local_display=local_text,
			international_display=international_text,
		)

	def _parse_with_provider(self, raw_phone: str, region_code: str | None) -> StandardizedPhoneNumber:
		if self._provider is None:
			raise ValueError("No phone rule for this region.")
		parsed = self._provider.parse(raw_phone, region_code)
		if not E164_PHONE.fullmatch(parsed.standard):
			raise ValueError("The phone number is not valid E.164.")
		static_rule = self._rules.get(parsed.region)
		if static_rule is not None:
			return self._build_from_rule(static_rule, parsed.national_number)
		return parsed


class PhoneStandardizer:
	"""Standardize phone numbers using constructor-injected parser and region services (CC-162, CC-P266)."""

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

	def for_local_display(
		self,
		raw_phone: object,
		*,
		region: str | None = None,
		user: str | None = None,
	) -> str:
		return self.standardize(raw_phone, region=region, user=user).local_display

	def for_international_display(
		self,
		raw_phone: object,
		*,
		region: str | None = None,
		user: str | None = None,
	) -> str:
		return self.standardize(raw_phone, region=region, user=user).international_display

	def for_display(
		self,
		raw_phone: object,
		*,
		region: str | None = None,
		user: str | None = None,
	) -> str:
		return self.standardize(raw_phone, region=region, user=user).display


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
	language_tag, language, region = _language(user)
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
	}


@cache
def measurement_system_table() -> tuple[str, Mapping[str, str]]:
	"""Default system and the system of each country, as listed in contracts/locales.json."""
	table = json.loads(MEASUREMENT_SYSTEMS_FILE.read_text(encoding="utf-8"))
	return table["default"], dict(table["countries"])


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


def user_region(user: str, language_region: str | None) -> str | None:
	"""Region of the user for cultural defaults: the user's country, then the language region."""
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
	text = lower(unicodedata.normalize("NFC", raw_text), language_tag)
	return unicodedata.normalize("NFC", text.casefold())


class SimpleTurkishStemmer:
	"""Small stand-in for a morphological provider. Only strip known suffixes."""

	def stem(self, word: str) -> str:
		for suffix in ("lardan", "lerden", "lar", "ler", "dan", "den"):
			if word.endswith(suffix) and len(word) >= len(suffix) + 3:
				return word.removesuffix(suffix)
		return word


class SimpleWordSegmenter:
	"""Stand-in for dictionary segmentation. Keep combining marks with their base."""

	def segment(self, text: str, language: str) -> tuple[str, ...]:
		parts = []
		for char in text:
			if parts and unicodedata.category(char).startswith("M"):
				parts[-1] += char
			elif char.isalnum():
				parts.append(char)
		return tuple(parts)


class DefaultSearchAnalyzer:
	def __init__(
		self,
		*,
		ignore_accents: bool = False,
		stemmer: TurkishStemmer | None = None,
		segmenter: WordSegmenter | None = None,
		synonyms: Mapping[str, list[str]] | None = None,
	):
		self.ignore_accents = ignore_accents
		self.stemmer = stemmer or SimpleTurkishStemmer()
		self.segmenter = segmenter or SimpleWordSegmenter()
		self.synonyms = synonyms or {}

	def normalize(self, text: str, language_tag: str) -> str:
		folded = fold_search_text(text, language_tag)
		if not self.ignore_accents:
			return folded
		# Fold Turkic I before decomposing accents. Keep marks in non-Latin scripts.
		letters = []
		latin = False
		for char in unicodedata.normalize("NFD", folded):
			if not unicodedata.category(char).startswith("M"):
				latin = unicodedata.name(char, "").startswith("LATIN ")
			elif latin:
				continue
			letters.append(char)
		return unicodedata.normalize("NFC", "".join(letters))

	def analyze(self, text: str, language_tag: str) -> tuple[frozenset[str], ...]:
		language = _base_language(language_tag)
		folded = self.normalize(text, language_tag)
		if language in {"ja", "zh", "th"}:
			words = self.segmenter.segment(folded, language)
		else:
			words = re.findall(r"\w+", folded)

		def key(word: str) -> str:
			return self.stemmer.stem(word) if language == "tr" else word

		groups = {}
		for name, aliases in self.synonyms.items():
			if not isinstance(name, str) or not isinstance(aliases, list):
				continue
			group = {
				key(self.normalize(alias.strip(), language_tag))
				for alias in (name, *aliases)
				if isinstance(alias, str) and alias.strip()
			}
			for member in group:
				groups.setdefault(member, set()).update(group)
		return tuple(frozenset(groups.get(root, (root,))) for root in map(key, words))


def search_text_matches(
	query,
	title,
	language_tag: str = "tr-TR",
	*,
	ignore_accents: bool = False,
	analyzer: SearchAnalyzer | None = None,
) -> bool:
	"""Preserve substring search and match contiguous sequences of equivalent words."""
	if analyzer is None:
		synonyms = (getattr(frappe, "conf", None) or {}).get("search_synonyms")
		default = DefaultSearchAnalyzer(
			ignore_accents=ignore_accents,
			synonyms=synonyms if isinstance(synonyms, Mapping) else None,
		)
		if default.normalize(query, language_tag).strip() in default.normalize(title, language_tag):
			return True
		analyzer = default
	query_keys = analyzer.analyze(query, language_tag)
	title_keys = analyzer.analyze(title, language_tag)
	return bool(query_keys) and any(
		all(keys & title_keys[start + offset] for offset, keys in enumerate(query_keys))
		for start in range(len(title_keys) - len(query_keys) + 1)
	)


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
	"""Show an amount in the language's number format with its own currency sign (CC-156).

	The amount and the currency code arrive separately. In Turkish 1250.05 TRY is "₺1.250,05",
	the same pattern as `Intl.NumberFormat("tr-TR", {style: "currency"})`. The minor unit always
	has its full digits, so 1250.5 becomes "₺1.250,50". An unknown code raises ValueError.
	The amount is never rounded: more digits than the minor unit, or a float, raise ValueError.
	"""
	parsed = parse_language_tag(language_tag)
	marks = NUMBER_MARKS.get(parsed[1]) if parsed else None
	if marks is None:
		raise ValueError("No number format for this language.")
	currency = CURRENCY_SIGNS.get(currency_code) if isinstance(currency_code, str) else None
	if currency is None:
		raise ValueError("The currency code is unknown.")
	if isinstance(amount, bool) or not isinstance(amount, Decimal | int):
		raise ValueError("The amount must be a Decimal or an integer.")
	exact = Decimal(amount)
	if not exact.is_finite():
		raise ValueError("The amount must be a finite number.")
	sign, digits = currency
	minor = Decimal(1).scaleb(-digits)
	if exact.quantize(minor) != exact:
		raise ValueError("The amount has more digits than the currency's minor unit.")
	whole, fraction = f"{abs(exact):.{digits}f}".split(".")
	grouped = f"{int(whole):,}".replace(",", marks[0])
	return f"{'-' if exact < 0 else ''}{sign}{grouped}{marks[1]}{fraction}"


def label_translator(user: str):
	"""Return a function that translates a label for the user (CC-159).

	The user's language comes first, then the company's language. An English language ends the
	search, because the source text is English. A missing translation gives the readable source
	title. A label that is a raw translation key gives `fallback_title` instead of the key.
	"""
	languages = _label_languages(user)

	def translate(source: str, *, context: str | None = None, fallback_title: str = "") -> str:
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


PREFERENCE_PATTERNS = {
	"hc": re.compile(r"h11|h12|h23|h24"),
	"fw": re.compile(r"mon|tue|wed|thu|fri|sat|sun"),
	"nu": re.compile(r"[a-z0-9]{3,8}"),
	"ca": re.compile(r"[a-z0-9]{3,8}(?:-[a-z0-9]{3,8})*"),
	"ms": re.compile(r"metric|ussystem|uksystem"),
}


def _unicode_keywords(extension: str) -> dict[str, str] | None:
	"""Read Unicode key/type pairs, including multi-part calendars. Reject duplicate keys."""
	parts = extension.split("-")
	keywords = {}
	index = 0
	while index < len(parts):
		key = parts[index]
		if not re.fullmatch(r"[a-z0-9][a-z]", key) or key in keywords:
			return None
		index += 1
		start = index
		while index < len(parts) and re.fullmatch(r"[a-z0-9]{3,8}", parts[index]):
			index += 1
		if start == index:
			return None
		keywords[key] = "-".join(parts[start:index])
	return keywords


def _formatting_preferences(tag: str, user: str) -> dict[str, str]:
	extension = tag.partition("-u-")[2]
	keywords = _unicode_keywords(extension) if extension else {}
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


def parse_language_tag(raw_tag) -> tuple[str, str, str | None] | None:
	"""Normalize the interface tag while keeping the language and region independent of -u-."""
	if not isinstance(raw_tag, str) or not raw_tag.isascii():
		return None
	base, separator, extension = raw_tag.strip().lower().replace("_", "-").partition("-u-")
	if separator and _unicode_keywords(extension) is None:
		return None
	parts = base.split("-")
	normal = [parts[0]]
	for part in parts[1:]:
		normal.append(part.title() if len(part) == 4 else part.upper())
	tag = "-".join(normal)
	match = BASE_LANGUAGE_TAG.fullmatch(tag)
	if not match:
		return None
	region = match.group(3)
	return tag + separator + extension, match.group(1), region if region and region.isalpha() else None


def user_region(user: str) -> str | None:
	"""Region of the user's language tag, such as "TR" for tr-TR. None when the tag has no region.

	This is the `region` field of the bootstrap locale.
	"""
	return _language(user)[2]


def decimal_separator_for_region(region: str | None) -> str:
	"""Decimal mark of a region's numbers: a comma for TR, a dot for GB or an unknown region."""
	return "," if isinstance(region, str) and region.upper() in COMMA_DECIMAL_REGIONS else "."


def _language(user: str) -> tuple[str, str, str | None]:
	for raw_language in (
		frappe.db.get_value("User", user, "language"),
		frappe.db.get_single_value("System Settings", "language"),
	):
		if parsed := parse_language_tag(raw_language):
			return parsed
	return parse_language_tag(DEFAULT_LANGUAGE_TAG)


def _label_languages(user: str) -> list[str]:
	"""Frappe language codes to try, each followed by its root such as "tr" for "tr-TR".

	A language the request names with `_lang` comes first, as in Frappe. Then the user's language,
	then the company's language from System Settings.
	"""
	form = getattr(frappe.local, "form_dict", None) or {}
	codes = []
	for raw_language in (
		form.get("_lang"),
		frappe.db.get_value("User", user, "language"),
		frappe.db.get_single_value("System Settings", "language"),
	):
		if parse_language_tag(raw_language) is None:
			continue
		code = raw_language.strip()
		for candidate in (code, code.split("-")[0].lower()):
			if candidate not in codes:
				codes.append(candidate)
	return codes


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


def _code(raw_code, pattern: re.Pattern) -> str | None:
	if not isinstance(raw_code, str):
		return None
	code = raw_code.strip().upper()
	return code if pattern.match(code) else None
