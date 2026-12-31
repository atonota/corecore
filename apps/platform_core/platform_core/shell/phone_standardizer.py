# SPDX-License-Identifier: MIT
"""Regional phone number rules, session region reading and E.164 standardization (CC-162, CC-P266)."""

import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import frappe

from platform_core.locale_chain import parse_language_tag, resolve_locale_chain
from platform_core.market_gate import open_markets

TENANT = "__default"
COUNTRY = re.compile(r"^[A-Z]{2}$")
# Country names that a site may store instead of the two-letter code (CC-162).
COUNTRY_NAMES = {"Türkiye": "TR", "Turkey": "TR"}
# Phone numbers in Northern Cyprus are +90 numbers. The private code has no numbering plan (D-20).
PHONE_REGIONS = {"QN": "TR"}

_THIS_MODULE = sys.modules[__name__]
_bound_runtime: Any = None


def bind_runtime(runtime_module: Any) -> None:
	"""Bind the `session_locale` module so test patches on `frappe` and `open_markets` apply here."""
	global _bound_runtime
	if _bound_runtime is None:
		_bound_runtime = runtime_module


def _runtime_owner() -> Any:
	if sys.modules.get(__name__) is _THIS_MODULE:
		return sys.modules.get("platform_core.shell.session_locale") or _bound_runtime
	return _bound_runtime or sys.modules.get("platform_core.shell.session_locale")


def _active_frappe() -> Any:
	owner = _runtime_owner()
	return getattr(owner, "frappe", frappe) if owner is not None else frappe


def _active_open_markets() -> list[str]:
	owner = _runtime_owner()
	loader = getattr(owner, "open_markets", open_markets) if owner is not None else open_markets
	return loader()


def _code(raw_code, pattern: re.Pattern) -> str | None:
	if not isinstance(raw_code, str):
		return None
	code = raw_code.strip().upper()
	return code if pattern.match(code) else None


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
		region = self._stored_region(user)
		return PHONE_REGIONS.get(region, region)

	def _stored_region(self, user: str | None) -> str | None:
		active_runtime = _active_frappe()
		active_user = user or getattr(getattr(active_runtime, "session", None), "user", None)
		db = getattr(active_runtime, "db", None)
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
		markets = _active_open_markets()
		if len(markets) == 1:
			return markets[0]
		if active_user and db is not None:
			return resolve_locale_chain(active_user, site=active_runtime, with_session=False).region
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
		return PHONE_REGIONS.get(country, country)
	if (parsed := parse_language_tag(region)) and parsed[2]:
		return parsed[2]
	raise ValueError("Invalid phone region.")
