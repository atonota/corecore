"""Billing address format, postal code and tax number check by billing country (AJA-1779, CC-P265, CC-P291).

The contract is `contracts/billing_identity.schema.json` (AJA-1776, CC-P265, CC-P291). The billing
country selects the address format in its `x-address-formats` table, derived from
`google/libaddressinput` (Apache-2.0). The interface language never selects it, so a Turkish address
needs a province on an English screen too. This module keeps no format list of its own: it reads the
contract file.

A refused draft gets HTTP 422. `billing_errors` in the response lists each problem with its field, a
code, the translation key and the translated sentence. Every message is one whole sentence, so no
sentence is built from parts. No external address validation service is called.

The tax number check has three results: `valid`, `invalid` and `unavailable`. `invalid` has two
sources. The format or check digit rule of the billing country (`x-tax-id-rules` in the contract)
rejects the number before any service call. Or the tax service rejects the number. When the service
is down or not set up, the result is `unavailable` and the draft is still saved. A country without a
rule goes straight to the tax service, as before.

EU numbers go to a VIES checker. The site setting `tax_id_vies_checker` names it. Only the fake
checker exists for now, so no real VIES request is ever sent from here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Protocol

import frappe
from frappe import _
from frappe.utils import now_datetime

from platform_core.private_countries import is_private_country, refuse_private_country
from platform_core.sdk.genui import ComponentCatalog

CONTRACT_NAME = "billing_identity.schema.json"
COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")
CONTROL_CHARACTER = re.compile(r"[\r\n\t]")
CONTEXT = "platform_core.billing_identity"
DISTRICT_CATALOGUE_DOCTYPE = "TRL District"
DISTRICT_CATALOGUE_APP = "tr_localization"
DISTRICT_CATALOGUE_READY_KEY = "trl_address_catalogue_ready"

# One whole English sentence per field and error code. Frappe uses the English source as the key.
MESSAGE_KEYS = {
	"party.kind": "Choose whether the billing party is a person or a company.",
	"party.name": "Enter the name or the company title.",
	"billing_address.billing_country": "Choose the billing country.",
	"billing_address.line1": "Enter the street address.",
	"billing_address.district": "Enter the district.",
	"billing_address.district.invalid": "Select a province and district from the installed district catalogue.",
	"billing_address.province": "Enter the province.",
	"billing_address.city": "Enter the city.",
	"billing_address.region": "Enter the region.",
	"billing_address.postal_code": "Enter the postal code.",
	"billing_address.postal_code.invalid": "Enter a valid postal code for the selected billing country.",
}

TaxIdChecker = Callable[[str, str], bool]


class BillingIdentityError(frappe.ValidationError):
	"""The billing data does not meet the format of its billing country."""

	http_status_code = 422


class TaxIdServiceUnavailableError(Exception):
	"""The tax service did not answer. Nothing is known about the number."""


# Site settings of the VIES checker. "fake" selects FakeViesChecker for trial sites and tests.
VIES_CHECKER_KEY = "tax_id_vies_checker"
FAKE_VIES_REJECTED_KEY = "tax_id_fake_vies_rejected"
FAKE_VIES_SILENT_KEY = "tax_id_fake_vies_silent"
_EU_SEPARATORS = re.compile(r"[\s.\-]")


class TaxIdRule(Protocol):
	"""The tax number rule of one billing country."""

	country: str

	def is_well_formed(self, tax_id: str) -> bool:
		"""True when the number meets the format and check digit rule of the country."""

	def service(self) -> TaxIdChecker | None:
		"""The checker of this rule. None means the checker of the caller is used."""


class TaxIdRuleRegistry:
	"""Tax number rules by billing country. A country has at most one rule."""

	def __init__(self) -> None:
		self._rules: dict[str, TaxIdRule] = {}

	def register(self, rule: TaxIdRule) -> None:
		if rule.country in self._rules:
			raise ValueError(f"A tax number rule for {rule.country} is already registered.")
		self._rules[rule.country] = rule

	def rule_for(self, country: str) -> TaxIdRule | None:
		return self._rules.get(country)


def _digits(tax_id: str, length: int) -> list[int] | None:
	if len(tax_id) != length or not all("0" <= char <= "9" for char in tax_id):
		return None
	return [int(char) for char in tax_id]


def is_valid_vkn(tax_id: str) -> bool:
	"""Check the 10 digit tax office number (VKN) with its check digit."""
	digits = _digits(tax_id, 10)
	if digits is None:
		return False
	total = 0
	for index, digit in enumerate(digits[:9]):
		shifted = (digit + 9 - index) % 10
		weighted = (shifted * 2 ** (9 - index)) % 9
		if shifted != 0 and weighted == 0:
			weighted = 9
		total += weighted
	return (10 - total % 10) % 10 == digits[9]


def is_valid_tckn(tax_id: str) -> bool:
	"""Check the 11 digit identity number (TCKN) with its two check digits."""
	digits = _digits(tax_id, 11)
	if digits is None or digits[0] == 0:
		return False
	tenth = (sum(digits[0:9:2]) * 7 - sum(digits[1:8:2])) % 10
	return digits[9] == tenth and digits[10] == sum(digits[:10]) % 10


class TurkeyTaxIdRule:
	"""Turkey: a 10 digit VKN or an 11 digit TCKN. The caller's tax service checks it next."""

	country = "TR"

	def is_well_formed(self, tax_id: str) -> bool:
		return is_valid_vkn(tax_id) or is_valid_tckn(tax_id)

	def service(self) -> TaxIdChecker | None:
		return None


class ViesChecker(Protocol):
	"""The VIES service of the EU. Raise TaxIdServiceUnavailableError when it does not answer."""

	def check_vat(self, vies_code: str, number: str) -> bool:
		"""True when VIES confirms the number, False when VIES rejects it."""


class FakeViesChecker:
	"""A VIES stand in. It never sends a request. Numbers are written with their VIES prefix."""

	def __init__(self, rejected: Iterable[str] = (), silent: Iterable[str] = ()) -> None:
		self._rejected = {_EU_SEPARATORS.sub("", number).upper() for number in rejected}
		self._silent = {_EU_SEPARATORS.sub("", number).upper() for number in silent}

	def check_vat(self, vies_code: str, number: str) -> bool:
		full_number = vies_code + number
		if full_number in self._silent:
			raise TaxIdServiceUnavailableError(full_number)
		return full_number not in self._rejected


def vies_checker_from_settings() -> ViesChecker | None:
	"""The VIES checker the site setting names. No setting or an unknown name gives None."""
	if frappe.conf.get(VIES_CHECKER_KEY) == "fake":
		return FakeViesChecker(
			frappe.conf.get(FAKE_VIES_REJECTED_KEY) or (), frappe.conf.get(FAKE_VIES_SILENT_KEY) or ()
		)
	return None


class EuVatRule:
	"""One EU country: the VAT format of the contract, then the VIES checker."""

	def __init__(
		self,
		country: str,
		pattern: str,
		vies_code: str,
		vies_checker: Callable[[], ViesChecker | None] = vies_checker_from_settings,
	) -> None:
		self.country = country
		self.vies_code = vies_code
		self._pattern = re.compile(pattern)
		self._vies_checker = vies_checker

	def number(self, tax_id: str) -> str | None:
		"""The number without separators and prefix, or None when its prefix is another country."""
		compact = _EU_SEPARATORS.sub("", tax_id).upper()
		if compact.startswith(self.vies_code):
			return compact[len(self.vies_code) :]
		if len(compact) >= 2 and compact[:2].isalpha() and compact[:2].isascii():
			# A two letter start that is a country code of another EU country is a wrong prefix.
			if compact[:2] in _eu_vies_codes():
				return None
		return compact

	def is_well_formed(self, tax_id: str) -> bool:
		number = self.number(tax_id)
		return number is not None and self._pattern.fullmatch(number) is not None

	def service(self) -> TaxIdChecker | None:
		vies = self._vies_checker()
		if vies is None:
			return None
		return lambda _country, tax_id: vies.check_vat(self.vies_code, self.number(tax_id) or "")


def contract_file() -> Path:
	here = Path(__file__).resolve()
	# In the image the contract sits in the app folder. In the repository it sits at the root.
	# Packaged wheels fall back to the verified app copy under config/.
	candidates = (
		here.parents[1] / "contracts" / CONTRACT_NAME,
		here.parents[3] / "contracts" / CONTRACT_NAME,
		here.parent / "config" / CONTRACT_NAME,
	)
	for candidate in candidates:
		if candidate.is_file():
			return candidate
	raise FileNotFoundError(CONTRACT_NAME)


@cache
def _contract() -> dict[str, Any]:
	return json.loads(contract_file().read_text(encoding="utf-8"))


def eu_countries() -> frozenset[str]:
	"""The EU member states of the contract: the countries of its EU VAT rules."""
	return frozenset(_contract()["x-tax-id-rules"]["EU"]["patterns"])


def _eu_vies_codes() -> set[str]:
	eu = _contract()["x-tax-id-rules"]["EU"]
	return {eu["vies_codes"].get(country, country) for country in eu["patterns"]}


@cache
def tax_id_rules() -> TaxIdRuleRegistry:
	"""The rules of the contract: Turkey and every EU country. Built on first use."""
	registry = TaxIdRuleRegistry()
	registry.register(TurkeyTaxIdRule())
	eu = _contract()["x-tax-id-rules"]["EU"]
	for country, pattern in eu["patterns"].items():
		registry.register(EuVatRule(country, pattern, eu["vies_codes"].get(country, country)))
	return registry


def _text(raw_text: Any) -> str:
	return raw_text.strip() if isinstance(raw_text, str) else ""


def _error(field: str, code: str = "required") -> dict[str, str]:
	key = MESSAGE_KEYS.get(f"{field}.{code}", MESSAGE_KEYS[field])
	return {"field": field, "code": code, "message_key": key, "message": _(key, context=CONTEXT)}


@dataclass(frozen=True, slots=True)
class AddressFormatSpec:
	"""Ordered fields, required fields and postal code rule for one billing country (CC-P265)."""

	format_key: str
	fields: tuple[str, ...]
	required: tuple[str, ...]
	postal_code_pattern: str | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.format_key, str) or not self.format_key.strip():
			raise ValueError("format_key must be a non-empty string.")
		if not self.fields or not all(isinstance(name, str) and name.strip() for name in self.fields):
			raise ValueError("fields must be a non-empty tuple of field names.")
		if not set(self.required).issubset(self.fields):
			raise ValueError("required fields must be a subset of fields.")
		if self.postal_code_pattern is not None:
			if not isinstance(self.postal_code_pattern, str) or not self.postal_code_pattern.strip():
				raise ValueError("postal_code_pattern must be a non-empty regex string or None.")
			re.compile(self.postal_code_pattern, re.ASCII)

	def matches_postal_code(self, postal_code: str) -> bool:
		if not isinstance(postal_code, str) or CONTROL_CHARACTER.search(postal_code):
			return False
		if self.postal_code_pattern is None:
			return True
		return re.fullmatch(self.postal_code_pattern, postal_code, re.ASCII) is not None

	def as_contract_dict(self) -> dict[str, Any]:
		return {
			"fields": list(self.fields),
			"required": list(self.required),
			"postal_code_pattern": self.postal_code_pattern,
		}


class AddressFormatRepository(Protocol):
	"""Collaborator that resolves the address format specification for a billing country."""

	def resolve(self, billing_country: str) -> AddressFormatSpec: ...


class ContractAddressFormatRepository:
	"""Load country address formats from `contracts/billing_identity.schema.json` (CC-P265)."""

	def __init__(self, format_table: Mapping[str, Mapping[str, Any]] | None = None) -> None:
		raw_table = _contract()["x-address-formats"] if format_table is None else format_table
		if not isinstance(raw_table, Mapping) or "default" not in raw_table:
			raise ValueError("Address format table must be a mapping containing 'default'.")
		parsed: dict[str, AddressFormatSpec] = {}
		for key, entry in raw_table.items():
			if not isinstance(entry, Mapping):
				raise ValueError(f"Address format entry {key!r} must be a mapping.")
			parsed[str(key)] = AddressFormatSpec(
				format_key=str(key),
				fields=tuple(entry.get("fields") or ()),
				required=tuple(entry.get("required") or ()),
				postal_code_pattern=entry.get("postal_code_pattern"),
			)
		self._formats = parsed

	def resolve(self, billing_country: str) -> AddressFormatSpec:
		return self._formats.get(billing_country, self._formats["default"])


class DistrictPairChecker(Protocol):
	"""Collaborator that checks Turkish province and district pairs when a site catalogue is active."""

	def is_valid_pair(self, province: str, district: str) -> bool: ...


class SiteDistrictPairChecker:
	"""Check Turkish province and district pairs against the active `TRL District` catalogue."""

	def __init__(
		self,
		doctype: str = DISTRICT_CATALOGUE_DOCTYPE,
		*,
		app_name: str = DISTRICT_CATALOGUE_APP,
	) -> None:
		if not isinstance(doctype, str) or not doctype.strip():
			raise TypeError("SiteDistrictPairChecker doctype must be a non-empty string.")
		if not isinstance(app_name, str) or not app_name.strip():
			raise TypeError("SiteDistrictPairChecker app_name must be a non-empty string.")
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

	def is_catalogue_active(self) -> bool:
		if self._is_module_closed():
			return False
		site_conf = self._site_conf()
		if site_conf is None or site_conf.get(DISTRICT_CATALOGUE_READY_KEY) is not True:
			return False
		db = getattr(frappe, "db", None)
		if db is None or not hasattr(db, "exists"):
			return False
		if not db.exists("DocType", self._doctype):
			return False
		return bool(db.exists(self._doctype, {"enabled": 1}))

	def is_valid_pair(self, province: str, district: str) -> bool:
		if not self.is_catalogue_active():
			return True
		return bool(
			frappe.db.exists(
				self._doctype,
				{"province": province, "district": district, "enabled": 1},
			)
		)


class BillingAddressValidator:
	"""Validate billing party and country address fields with constructor-injected collaborators."""

	def __init__(
		self,
		format_repository: AddressFormatRepository | None = None,
		district_checker: DistrictPairChecker | None = None,
	) -> None:
		if format_repository is not None and not callable(getattr(format_repository, "resolve", None)):
			raise TypeError("BillingAddressValidator requires a format_repository with resolve(country).")
		if district_checker is not None and not callable(getattr(district_checker, "is_valid_pair", None)):
			raise TypeError(
				"BillingAddressValidator requires a district_checker with is_valid_pair(province, district)."
			)
		self._format_repository = (
			ContractAddressFormatRepository() if format_repository is None else format_repository
		)
		self._district_checker = SiteDistrictPairChecker() if district_checker is None else district_checker

	def validate_address(self, address_input: Mapping[str, Any]) -> list[dict[str, str]]:
		errors: list[dict[str, str]] = []
		country = address_input.get("billing_country")
		if not isinstance(country, str) or not COUNTRY_CODE.fullmatch(country):
			errors.append(_error("billing_address.billing_country", "invalid"))
			return errors
		if is_private_country(country):
			# An invoice leaves the system, so a private code cannot be its country (D-20).
			errors.append(_error("billing_address.billing_country", "invalid"))
			return errors

		spec = self._format_repository.resolve(country)
		missing_fields: set[str] = set()
		for field_name in spec.required:
			if not _text(address_input.get(field_name)):
				missing_fields.add(field_name)
				errors.append(_error(f"billing_address.{field_name}"))

		raw_postal = address_input.get("postal_code")
		if "postal_code" not in missing_fields and raw_postal is not None:
			if not isinstance(raw_postal, str) or CONTROL_CHARACTER.search(raw_postal):
				errors.append(_error("billing_address.postal_code", "invalid"))
			else:
				postal_text = raw_postal.strip().upper()
				if postal_text and not spec.matches_postal_code(postal_text):
					errors.append(_error("billing_address.postal_code", "invalid"))

		if country == "TR" and not ({"province", "district"} & missing_fields):
			province_text = _text(address_input.get("province"))
			district_text = _text(address_input.get("district"))
			if not self._district_checker.is_valid_pair(province_text, district_text):
				errors.append(_error("billing_address.district", "invalid"))

		return errors

	def validate_billing(self, billing: Mapping[str, Any]) -> dict[str, Any]:
		party = dict(billing.get("party") or {})
		address = dict(billing.get("billing_address") or {})
		errors: list[dict[str, str]] = []

		if party.get("kind") not in ("person", "company"):
			errors.append(_error("party.kind", "invalid"))
		party["name"] = _text(party.get("name"))
		if not party["name"]:
			errors.append(_error("party.name"))
		party["tax_id"] = _text(party.get("tax_id")) or None

		errors.extend(self.validate_address(address))

		if errors:
			frappe.local.response["billing_errors"] = errors
			frappe.throw(errors[0]["message"], BillingIdentityError)
		if isinstance(address.get("postal_code"), str):
			cleaned_postal = address["postal_code"].strip().upper()
			address["postal_code"] = cleaned_postal or None
		return {**billing, "party": party, "billing_address": address}


class AddressFormatReadService:
	"""Return the validated address form format and registered GenUI base components (CC-P265)."""

	def __init__(
		self,
		format_repository: AddressFormatRepository | None = None,
		component_catalog: ComponentCatalog | None = None,
	) -> None:
		if format_repository is not None and not callable(getattr(format_repository, "resolve", None)):
			raise TypeError("AddressFormatReadService requires a format_repository with resolve(country).")
		if component_catalog is not None and not isinstance(component_catalog, ComponentCatalog):
			raise TypeError("AddressFormatReadService requires a ComponentCatalog instance.")
		self._format_repository = (
			ContractAddressFormatRepository() if format_repository is None else format_repository
		)
		self._component_catalog = ComponentCatalog() if component_catalog is None else component_catalog

	def read_format(self, billing_country: object) -> dict[str, Any]:
		if (
			not isinstance(billing_country, str)
			or not COUNTRY_CODE.fullmatch(billing_country)
			or is_private_country(billing_country)
		):
			errors = [_error("billing_address.billing_country", "invalid")]
			frappe.local.response["billing_errors"] = errors
			frappe.throw(errors[0]["message"], BillingIdentityError)

		spec = self._format_repository.resolve(billing_country)
		base_component = self._component_catalog.fallback_definition()
		components = [
			base_component.build({"field": field_name, "editable": True}) for field_name in spec.fields
		]
		return {
			"billing_country": billing_country,
			"format_key": spec.format_key,
			"fields": list(spec.fields),
			"required": list(spec.required),
			"postal_code_pattern": spec.postal_code_pattern,
			"components": components,
		}


def address_format(country: str) -> dict[str, Any]:
	"""The address format of a billing country. Unknown countries use the default format."""
	formats = _contract()["x-address-formats"]
	return formats.get(country, formats["default"])


def validate(billing: dict[str, Any]) -> dict[str, Any]:
	"""Check the billing data. Return a cleaned copy or raise BillingIdentityError."""
	return BillingAddressValidator().validate_billing(billing)


def check_tax_id(country: str, tax_id: str, checker: TaxIdChecker | None) -> dict[str, str]:
	"""Check the country rule, then ask the tax service.

	A number that breaks the rule of its country gives `invalid` and the service is not called.
	A silent or missing service gives `unavailable`, never `invalid`. When no checker is given,
	the checker of the rule is used, for example the VIES checker for an EU country.
	"""
	refuse_private_country(country)
	rule = tax_id_rules().rule_for(country)
	if rule is not None and not rule.is_well_formed(tax_id):
		return {"result": "invalid", "checked_at": now_datetime().isoformat(), "billing_country": country}
	if checker is None and rule is not None:
		checker = rule.service()
	tax_id_result = "unavailable"
	if checker is not None:
		try:
			tax_id_result = "valid" if checker(country, tax_id) else "invalid"
		except Exception:
			# Timeout, network error or a service error: the number is not known to be wrong.
			frappe.log_error(title=_("Tax number service did not answer", context=CONTEXT))
			tax_id_result = "unavailable"
	return {"result": tax_id_result, "checked_at": now_datetime().isoformat(), "billing_country": country}


def save_draft(doctype: str, values: dict[str, Any], billing: dict[str, Any], checker: TaxIdChecker | None):
	"""Save the draft after the address check. Return the record and the tax number check."""
	clean = validate(billing)
	tax_check = None
	if clean["party"]["tax_id"]:
		tax_check = check_tax_id(
			clean["billing_address"]["billing_country"], clean["party"]["tax_id"], checker
		)
		frappe.local.response["tax_id_check"] = tax_check
	doc = frappe.get_doc({**values, "doctype": doctype}).insert()
	return doc, tax_check
