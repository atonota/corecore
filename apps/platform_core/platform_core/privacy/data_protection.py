# SPDX-License-Identifier: MIT
"""Data protection rule of each market and the versioned sub-processor list (CC-P338).

The contract is `contracts/data_protection.schema.json`.

- `LawRegistry` reads `config/data_protection_laws.json`. Each law record carries the retention
  period, the consent age and the data portability rule. CC-P293 reads the retention period with
  `retention_days`. A country with no law record is refused, so no market runs without a rule.
- `SubprocessorRegistry` keeps the sub-processor list in versions. Adding a sub-processor opens a
  new version. An old version is never changed, so a legal text page can still show it.
- A law that sets no consent age has `null`. The caller then uses its own age rule.
- The values are product defaults. Each record has a review state. This module makes no legal
  decision and holds no legal text.
"""

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, Protocol

import frappe
from frappe import _

CONTEXT = "platform_core.privacy"
LAWS_FILE = Path(__file__).resolve().parents[1] / "config" / "data_protection_laws.json"
SUBPROCESSOR_DOCTYPE = "PLT Subprocessor List"
COUNTRY = re.compile(r"^[A-Z]{2}$")
REVIEW_STATES = ("pending_legal_review", "approved")
# Project owner decision, 26 December 2026. The contract repeats it in `x-first-subprocessor-list`.
FIRST_SUBPROCESSORS = ({"name": "Hetzner"}, {"name": "Amazon AWS"})
SUBPROCESSOR_KEYS = {"name": 140, "purpose": 280, "location": 2}


class NoDataProtectionRuleError(frappe.ValidationError):
	"""No law record covers the country. The market cannot take personal data."""

	http_status_code = 422


class SubprocessorListError(frappe.ValidationError):
	"""The sub-processor entry or the asked list version is not valid."""

	http_status_code = 422


def _country(raw_country: Any) -> str:
	code = raw_country.strip().upper() if isinstance(raw_country, str) else ""
	if not COUNTRY.match(code):
		frappe.throw(_("Choose a valid country.", context=CONTEXT), NoDataProtectionRuleError)
	return code


def _check_law(law: dict[str, Any]) -> None:
	"""Refuse a registry that breaks the contract. A broken record must not reach a user."""
	retention = law["retention"]["days_after_account_closure"]
	age = law["consent"]["minimum_age"]
	if not isinstance(retention, int) or retention < 1 or (
		age is not None and (not isinstance(age, int) or age < 1)
	):
		raise ValueError(f"{law['law_id']}: retention must be a positive integer and so must a set consent age")
	if law["review"] not in REVIEW_STATES:
		raise ValueError(f"{law['law_id']}: unknown review state")
	location = law["data_location"]
	if location["in_country_storage"] and not location.get("warning_code"):
		raise ValueError(f"{law['law_id']}: in-country storage needs a warning code")


class LawRegistry:
	"""The law record of each market. A country is listed under one law only."""

	def __init__(self, laws: Iterable[dict[str, Any]], version: str):
		self.version = version
		self._by_country: dict[str, dict[str, Any]] = {}
		for law in laws:
			_check_law(law)
			for country in law["countries"]:
				if country in self._by_country:
					raise ValueError(f"{country} is listed under two laws")
				self._by_country[country] = law

	@classmethod
	def from_file(cls, path: Path = LAWS_FILE) -> "LawRegistry":
		registry = json.loads(path.read_text(encoding="utf-8"))
		return cls(registry["laws"], registry["registry_version"])

	def law_for(self, country: Any) -> dict[str, Any]:
		code = _country(country)
		law = self._by_country.get(code)
		if law is None:
			frappe.throw(
				_("No data protection rule is recorded for this country.", context=CONTEXT),
				NoDataProtectionRuleError,
			)
		return law

	def rule_for(self, country: Any) -> dict[str, Any]:
		"""The rule of one country in the `country_rule` shape of the contract."""
		code = _country(country)
		law = self.law_for(code)
		consent = law["consent"]
		location = law["data_location"]
		warnings = []
		if location["in_country_storage"]:
			warnings.append(
				{
					"code": location["warning_code"],
					"message": _(
						"The law of this country asks that personal data is first stored in the country.",
						context=CONTEXT,
					),
				}
			)
		return {
			"country": code,
			"law_id": law["law_id"],
			"name": law["name"],
			"retention_days": law["retention"]["days_after_account_closure"],
			"consent_age": consent.get("by_country", {}).get(code, consent["minimum_age"]),
			"portability": dict(law["portability"]),
			"data_location": dict(location),
			"review": law["review"],
			"warnings": warnings,
		}

	def retention_days(self, country: Any) -> int:
		"""Days that personal data stays after the account is closed. CC-P293 reads this value."""
		return self.law_for(country)["retention"]["days_after_account_closure"]


@cache
def laws() -> LawRegistry:
	return LawRegistry.from_file()


def rule_for_country(country: Any) -> dict[str, Any]:
	return laws().rule_for(country)


def retention_days(country: Any) -> int:
	return laws().retention_days(country)


# Sub-processor list ------------------------------------------------------------------------


class SubprocessorStore(Protocol):
	"""Storage of the published list versions. A stored version is never changed."""

	def latest_version(self) -> int:
		"""The highest published version. 0 when no list is published."""

	def read(self, list_version: int) -> dict[str, Any] | None:
		"""One version in the `subprocessor_list` shape, or None."""

	def insert(self, record: dict[str, Any]) -> None:
		"""Store a new version. Refuse a version number that exists."""


class FrappeSubprocessorStore:
	"""Each version is one `PLT Subprocessor List` record. The DocType refuses changes and deletes."""

	def latest_version(self) -> int:
		rows = frappe.get_all(
			SUBPROCESSOR_DOCTYPE, order_by="list_version desc", limit=1, pluck="list_version"
		)
		return int(rows[0]) if rows else 0

	def read(self, list_version: int) -> dict[str, Any] | None:
		row = frappe.db.get_value(
			SUBPROCESSOR_DOCTYPE,
			{"list_version": list_version},
			["list_version", "published_at", "subprocessors"],
			as_dict=True,
		)
		if not row:
			return None
		return {
			"list_version": int(row["list_version"]),
			"published_at": str(row["published_at"]),
			"subprocessors": json.loads(row["subprocessors"]),
		}

	def insert(self, record: dict[str, Any]) -> None:
		# ignore-permissions: server-side helper with no write endpoint; the DocType grants only read.
		frappe.get_doc(
			{
				"doctype": SUBPROCESSOR_DOCTYPE,
				"list_version": record["list_version"],
				"published_at": record["published_at"],
				"subprocessors": json.dumps(record["subprocessors"], ensure_ascii=False),
			}
		).insert(ignore_permissions=True)


def _entry(raw: Any) -> dict[str, str]:
	if not isinstance(raw, dict) or set(raw) - set(SUBPROCESSOR_KEYS):
		frappe.throw(_("The sub-processor entry has unknown fields.", context=CONTEXT), SubprocessorListError)
	entry = {}
	for key, limit in SUBPROCESSOR_KEYS.items():
		field_text = raw.get(key)
		if field_text is None:
			continue
		text = field_text.strip() if isinstance(field_text, str) else ""
		if not text or len(text) > limit or (key == "location" and not COUNTRY.match(text)):
			frappe.throw(_("The sub-processor entry is not valid.", context=CONTEXT), SubprocessorListError)
		entry[key] = text
	if "name" not in entry:
		frappe.throw(_("Enter the name of the sub-processor.", context=CONTEXT), SubprocessorListError)
	return entry


class SubprocessorRegistry:
	"""The versioned sub-processor list. Legal text pages read the list from here."""

	def __init__(self, store: SubprocessorStore, clock=None):
		self.store = store
		self.clock = clock or (lambda: datetime.now(UTC))

	def _publish(self, subprocessors: list[dict[str, str]]) -> dict[str, Any]:
		record = {
			"list_version": self.store.latest_version() + 1,
			"published_at": self.clock().astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
			+ "Z",
			"subprocessors": subprocessors,
		}
		self.store.insert(record)
		return record

	def ensure_first_list(self) -> dict[str, Any]:
		"""Publish version 1 with the first list of the project owner. Repeating it changes nothing."""
		if self.store.latest_version():
			return self.current()
		return self._publish([dict(entry) for entry in FIRST_SUBPROCESSORS])

	def current(self) -> dict[str, Any]:
		latest = self.store.latest_version()
		if not latest:
			frappe.throw(_("No sub-processor list is published.", context=CONTEXT), SubprocessorListError)
		return self.store.read(latest)

	def version(self, list_version: Any) -> dict[str, Any]:
		# A plain digit check, so the file also parses on the Python 3.12 security tools.
		text = str(list_version).strip() if isinstance(list_version, int | str) else ""
		number = int(text) if text.isascii() and text.isdigit() else 0
		record = self.store.read(number) if number > 0 else None
		if record is None:
			frappe.throw(
				_("This sub-processor list version does not exist.", context=CONTEXT), SubprocessorListError
			)
		return record

	def add(self, raw_entry: Any) -> dict[str, Any]:
		"""Open a new version with the new entry. The old version stays as it was."""
		entry = _entry(raw_entry)
		current = self.current()["subprocessors"]
		if any(row["name"].casefold() == entry["name"].casefold() for row in current):
			frappe.throw(
				_("This sub-processor is already on the list.", context=CONTEXT), SubprocessorListError
			)
		return self._publish([*map(dict, current), entry])


def subprocessors() -> SubprocessorRegistry:
	return SubprocessorRegistry(FrappeSubprocessorStore())


def ensure_first_list() -> None:
	"""Install and migrate hook. Publish version 1 when the site has no list."""
	subprocessors().ensure_first_list()
