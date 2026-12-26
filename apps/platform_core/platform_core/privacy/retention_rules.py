# SPDX-License-Identifier: MIT
"""Retention period by the data protection rule of the tenant's country (CC-P293).

The rules live in one file: `platform_core/config/retention_rules.json`. The file is keyed by
country and record type. Each rule carries the period in days and the code of its legal basis,
for example `KVKK-7`. The values in the file are examples. A legal adviser sets the real periods.

The billing country of the tenant selects the rule. A country without a rule for the record type
falls back to the platform default, and the answer says so in `source`.

`retention_rule` is a pure function: it reads only its arguments. `TenantRetentionPolicy` is the
entry for product code. It reads the tenant's billing country through a reader it gets in its
constructor. This module deletes nothing. Deletion code keeps its own flow and asks this module
for the period.

The rule file must not repeat a key. A JSON reader keeps only the last of two equal keys, so a
repeated rule would silently replace the first one. `load_rules` refuses such a file.
"""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

RULES_FILE = Path(__file__).resolve().parents[1] / "config" / "retention_rules.json"
COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")
RECORD_TYPE = re.compile(r"^[a-z][a-z0-9_]*$")
LEGAL_BASIS = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)*$")
SOURCE_COUNTRY = "country"
SOURCE_DEFAULT = "platform_default"
# `status` marks the values as examples until a legal adviser sets the real periods.
TOP_LEVEL_KEYS = {"status", "platform_default", "countries"}


class RetentionRulesError(ValueError):
	"""The retention rule file breaks its contract."""


class DuplicateRuleKeyError(RetentionRulesError):
	"""The retention rule file repeats a key."""


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
	parsed: dict[str, Any] = {}
	for key, rule_part in pairs:
		if key in parsed:
			raise DuplicateRuleKeyError(f"The retention rule file repeats the key {key!r}.")
		parsed[key] = rule_part
	return parsed


def _check_rule(where: str, rule: Any) -> None:
	if not isinstance(rule, dict) or set(rule) != {"days", "legal_basis"}:
		raise RetentionRulesError(f"{where} needs exactly 'days' and 'legal_basis'.")
	days = rule["days"]
	if isinstance(days, bool) or not isinstance(days, int) or days < 1:
		raise RetentionRulesError(f"{where}: 'days' is a whole number of at least 1.")
	if not isinstance(rule["legal_basis"], str) or not LEGAL_BASIS.match(rule["legal_basis"]):
		raise RetentionRulesError(f"{where}: 'legal_basis' is a code such as KVKK-7.")


def _check_rule_set(where: str, rules: Any) -> None:
	if not isinstance(rules, dict) or not rules:
		raise RetentionRulesError(f"{where} needs at least one record type.")
	for record_type, rule in rules.items():
		if not RECORD_TYPE.match(record_type):
			raise RetentionRulesError(f"{where}: {record_type!r} is not a record type name.")
		_check_rule(f"{where}.{record_type}", rule)


def check_rules(rules: Any) -> dict[str, Any]:
	"""Check the shape of parsed rules. Return the rules unchanged."""
	if not isinstance(rules, dict):
		raise RetentionRulesError("The retention rules are one JSON object.")
	unknown_parts = set(rules) - TOP_LEVEL_KEYS
	if unknown_parts:
		raise RetentionRulesError(f"Unknown parts in the retention rules: {sorted(unknown_parts)}.")
	_check_rule_set("platform_default", rules.get("platform_default"))
	countries = rules.get("countries")
	if not isinstance(countries, dict):
		raise RetentionRulesError("'countries' is an object keyed by country code.")
	for country, country_rules in countries.items():
		if not COUNTRY_CODE.match(country):
			raise RetentionRulesError(f"{country!r} is not a two letter country code.")
		_check_rule_set(f"countries.{country}", country_rules)
		unknown = set(country_rules) - set(rules["platform_default"])
		if unknown:
			raise RetentionRulesError(
				f"countries.{country} names record types without a platform default: {sorted(unknown)}."
			)
	return rules


def load_rules(text: str) -> dict[str, Any]:
	"""Parse and check rule file text. A repeated key or a wrong shape raises an error."""
	return check_rules(json.loads(text, object_pairs_hook=_unique_keys))


def read_rules_file(path: Path = RULES_FILE) -> dict[str, Any]:
	return load_rules(path.read_text(encoding="utf-8"))


def _country(billing_country: Any) -> str | None:
	code = billing_country.strip().upper() if isinstance(billing_country, str) else ""
	return code if COUNTRY_CODE.match(code) else None


def retention_rule(rules: dict[str, Any], billing_country: Any, record_type: str) -> dict[str, Any]:
	"""The retention rule for one record type in the tenant's billing country.

	A country rule wins. Without one, the platform default applies and `source` says
	`platform_default`. An unknown record type raises `KeyError`.
	"""
	default = rules["platform_default"]
	if record_type not in default:
		raise KeyError(f"No retention rule exists for the record type {record_type!r}.")
	country = _country(billing_country)
	country_rule = rules["countries"].get(country, {}).get(record_type) if country else None
	rule = country_rule or default[record_type]
	return {
		"billing_country": country,
		"record_type": record_type,
		"days": rule["days"],
		"legal_basis": rule["legal_basis"],
		"source": SOURCE_COUNTRY if country_rule else SOURCE_DEFAULT,
	}


def site_billing_country() -> str | None:
	"""The tenant's billing country: the site's global default `billing_country`."""
	import frappe

	return frappe.db.get_default("billing_country")


class TenantRetentionPolicy:
	"""Retention rules of the current tenant. Product code asks this class for a period."""

	def __init__(
		self,
		billing_country: Callable[[], str | None] = site_billing_country,
		rules: Callable[[], dict[str, Any]] = read_rules_file,
	) -> None:
		self._billing_country = billing_country
		self._rules = rules

	def rule(self, record_type: str) -> dict[str, Any]:
		return retention_rule(self._rules(), self._billing_country(), record_type)
