# SPDX-License-Identifier: MIT
"""Customer segments built only from consented data (CC-P437).

A segment is a group of customers that share a trait. A user defines it with conditions, not code:
each condition is `{"field", "op", "value"}` data. The core knows no customer table. An app names
its customer source in its own `hooks.py`:

	customer_segment_source = "customer_profiles.segments.ProfileSource"

- A condition that names a sensitive field is refused. The list covers the special categories of
  personal data and identity numbers. A site adds its own fields in `customer_segment_sensitive_fields`.
- Every build and every later use reads the consent again. A customer is a member only while the
  `personalization` purpose of the own `PLT Consent Preference` record is open.
- The source is asked only for the condition fields, never for every customer field.
- This module only lists members. It never sends a message to a segment.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

SOURCE_HOOK = "customer_segment_source"
SENSITIVE_SETTING = "customer_segment_sensitive_fields"
CONSENT_DOCTYPE = "PLT Consent Preference"
CONSENT_PURPOSE = "personalization"
FIELD = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
CONDITION_KEYS = frozenset({"field", "op", "value"})
MAX_CONDITIONS = 20
MAX_LIST_VALUES = 100
VALUE_OPERATORS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "in"})
FLAG_OPERATORS = frozenset({"truthy", "falsy"})
# Special categories of personal data (KVKK article 6, GDPR article 9) and identity numbers.
SENSITIVE_WORDS = frozenset(
	{
		"health", "medical", "diagnosis", "disability", "blood", "genetic", "biometric", "religion",
		"religious", "belief", "sect", "ethnic", "ethnicity", "race", "racial", "political", "union",
		"sexual", "criminal", "conviction", "password", "passport", "iban",
	}
)  # fmt: skip
SENSITIVE_FIELDS = frozenset({"national_id", "identity_number", "tax_id", "card_number", "sex_life"})


class SegmentError(ValueError):
	"""The segment definition is not valid."""


class SensitiveFieldError(SegmentError):
	"""A condition names a sensitive field. Segments never use sensitive data."""


@dataclass(frozen=True)
class Condition:
	field: str
	op: str
	operand: Any = None


@dataclass(frozen=True)
class Segment:
	name: str
	conditions: tuple[Condition, ...]

	def as_dict(self) -> dict[str, Any]:
		return {"name": self.name, "conditions": [_raw(condition) for condition in self.conditions]}


def _raw(condition: Condition) -> dict[str, Any]:
	if condition.op in FLAG_OPERATORS:
		return {"field": condition.field, "op": condition.op}
	operand = list(condition.operand) if isinstance(condition.operand, tuple) else condition.operand
	return {"field": condition.field, "op": condition.op, "value": operand}


class CustomerSource(Protocol):
	def customers(self, fields: tuple[str, ...]) -> Iterable[Mapping[str, Any]]:
		"""Rows with `customer`, `user` and the asked fields, limited to what the session user may read."""
		...


class SiteConsentReader:
	"""Reads the personalization consent of one user from the current site."""

	def __init__(self, db: Any) -> None:
		self._db = db

	def allows(self, user: Any) -> bool:
		if not isinstance(user, str) or not user:
			return False
		row = self._db.get_value(CONSENT_DOCTYPE, {"user": user}, [CONSENT_PURPOSE, "withdrawn_at"], as_dict=True)
		return bool(row and row.get(CONSENT_PURPOSE) and not row.get("withdrawn_at"))


def _scalar(candidate: Any) -> bool:
	return candidate is None or isinstance(candidate, (str, int, float, bool))


class CustomerSegments:
	"""Define a segment and list its consenting members."""

	def __init__(self, source: CustomerSource, consent: SiteConsentReader, extra_sensitive: Iterable[str] = ()) -> None:
		self._source = source
		self._consent = consent
		self._sensitive = SENSITIVE_FIELDS | {f for f in extra_sensitive if isinstance(f, str)}

	def _check_field(self, field: Any) -> str:
		if not isinstance(field, str) or not FIELD.match(field) or field in ("customer", "user"):
			raise SegmentError("A condition field must be a plain customer field name.")
		if field in self._sensitive or set(field.split("_")) & SENSITIVE_WORDS:
			raise SensitiveFieldError(f"The field '{field}' holds sensitive data and cannot define a segment.")
		return field

	def _condition(self, raw: Any) -> Condition:
		if isinstance(raw, Condition):
			raw = _raw(raw)
		if not isinstance(raw, Mapping) or set(raw) - CONDITION_KEYS:
			raise SegmentError("A condition has only a field, an operator and a value.")
		field, op, operand = self._check_field(raw.get("field")), raw.get("op"), raw.get("value")
		if op in FLAG_OPERATORS:
			return Condition(field, op)
		if op not in VALUE_OPERATORS:
			raise SegmentError("The condition operator is not known.")
		if op == "in":
			if not isinstance(operand, list) or len(operand) > MAX_LIST_VALUES or not all(map(_scalar, operand)):
				raise SegmentError("The operator 'in' needs a short list of plain values.")
			return Condition(field, op, tuple(operand))
		if not _scalar(operand):
			raise SegmentError("A condition value must be a plain value.")
		return Condition(field, op, operand)

	def define(self, name: Any, conditions: Any) -> Segment:
		if not isinstance(name, str) or not name.strip():
			raise SegmentError("Give the segment a name.")
		if not isinstance(conditions, (list, tuple)) or not 0 < len(conditions) <= MAX_CONDITIONS:
			raise SegmentError(f"A segment needs between 1 and {MAX_CONDITIONS} conditions.")
		return Segment(name.strip(), tuple(self._condition(raw) for raw in conditions))

	def members(self, segment: Segment) -> list[str]:
		"""Check the stored definition again and read every consent at this use."""
		segment = self.define(segment.name, list(segment.conditions))
		fields = tuple(dict.fromkeys(c.field for c in segment.conditions))
		found = []
		for row in self._source.customers(fields):
			if self._consent.allows(row.get("user")) and all(_matches(row.get(c.field), c) for c in segment.conditions):
				found.append(row["customer"])
		return found

	def build(self, name: Any, conditions: Any) -> dict[str, Any]:
		segment = self.define(name, conditions)
		return {"segment": segment.as_dict(), "members": self.members(segment)}


def _matches(actual: Any, condition: Condition) -> bool:
	op, expected = condition.op, condition.operand
	try:
		return {
			"truthy": lambda: bool(actual),
			"falsy": lambda: not actual,
			"eq": lambda: actual == expected,
			"ne": lambda: actual != expected,
			"in": lambda: actual in expected,
			"gt": lambda: actual is not None and actual > expected,
			"gte": lambda: actual is not None and actual >= expected,
			"lt": lambda: actual is not None and actual < expected,
			"lte": lambda: actual is not None and actual <= expected,
		}[op]()
	except TypeError:
		return False


def current_customer_segments() -> CustomerSegments:
	"""The segment service of the current site for a signed-in user."""
	import frappe

	if getattr(frappe.session, "user", "Guest") in ("", "Guest"):
		raise PermissionError("Sign in to use customer segments.")
	paths = list(dict.fromkeys(p for p in frappe.get_hooks(SOURCE_HOOK) or [] if isinstance(p, str) and p))
	if len(paths) != 1:
		raise SegmentError("Install exactly one customer source to use customer segments.")
	extra = (frappe.conf or {}).get(SENSITIVE_SETTING) or ()
	return CustomerSegments(frappe.get_attr(paths[0])(), SiteConsentReader(frappe.db), extra)
