# SPDX-License-Identifier: MIT
"""Legal hold and the conflict rule between erasure and statutory retention (CC-P323).

A `PLT Legal Hold` record freezes data of the company site. Its scope is one of:

- `Person`: every record of one user,
- `Document Type`: every record of one DocType,
- `Record`: one record.

`ErasureResolver` decides what an erasure request may do. The order is fixed:

1. legal hold: nothing changes, the answer names the hold,
2. statutory retention: the record stays, its personal fields are masked,
3. erasure: the record is deleted.

Statutory retention comes from the `legal_retention_rules` hook of the installed apps. Each entry is a
dotted path to a callable `(doctype, name) -> str | None`. A non-empty text is the legal basis of the
retention. This module writes no retention period: the country rule of the data protection law gives it.

Only the `PLT Legal Hold Manager` role places or releases a hold. Every change goes to the audit history.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from platform_core.privacy import masking

LEGAL_HOLD = "PLT Legal Hold"
MANAGER_ROLE = "PLT Legal Hold Manager"
PERSON = "Person"
DOCUMENT_TYPE = "Document Type"
RECORD = "Record"
SCOPES = (PERSON, DOCUMENT_TYPE, RECORD)
ACTIVE = "Active"
RELEASED = "Released"
RETENTION_HOOK = "legal_retention_rules"
TRANSLATION_CONTEXT = "platform_core.privacy"
HOLD_FIELDS = ["name", "scope", "user", "reference_doctype", "reference_name"]
# P-3: a site holds few active holds. The reads stay bounded anyway.
HOLD_LIMIT = 500

HOLD = "hold"
RETAIN = "retain_masked"
ERASE = "erase"

TEXT_TYPES = frozenset(
	("Data", "Small Text", "Text", "Long Text", "Text Editor", "Code", "HTML Editor", "Markdown Editor")
)


def _runtime(runtime: Any = None) -> Any:
	if runtime is not None:
		return runtime
	import frappe

	return frappe


def _translate(runtime: Any, message: str) -> str:
	translator = getattr(runtime, "_", None)
	if not callable(translator):
		return message
	return translator(message, context=TRANSLATION_CONTEXT)


@dataclass(frozen=True, slots=True)
class ErasureDecision:
	"""What an erasure request may do with the data, and why."""

	action: str
	reason: str
	legal_hold: str | None = None
	retention_basis: str | None = None

	def as_dict(self) -> dict[str, Any]:
		answer: dict[str, Any] = {"decision": self.action, "reason": self.reason}
		if self.legal_hold:
			answer["legal_hold"] = self.legal_hold
		if self.retention_basis:
			answer["retention_basis"] = self.retention_basis
		return answer


class LegalHoldStore:
	"""Reads the active holds of the current site through Frappe."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	@property
	def frappe(self) -> Any:
		return _runtime(self._runtime)

	def _active(self, filters: dict) -> list:
		return self.frappe.get_all(
			LEGAL_HOLD,
			filters={"status": ACTIVE, **filters},
			fields=HOLD_FIELDS,
			order_by="name asc",
			limit=HOLD_LIMIT,
		)

	def for_person(self, user: str) -> list:
		return self._active({"scope": PERSON, "user": user})

	def for_doctype(self, doctype: str) -> list:
		return self._active({"scope": DOCUMENT_TYPE, "reference_doctype": doctype})

	def for_record(self, doctype: str, name: str) -> list:
		return self._active({"scope": RECORD, "reference_doctype": doctype, "reference_name": name})

	def data_holds(self) -> list:
		"""Active holds on a DocType or a record. Person holds are read by `for_person`."""
		return self._active({"scope": ("in", (DOCUMENT_TYPE, RECORD))})

	def person_fields(self, doctype: str) -> set[str]:
		"""Fields of a DocType that bind a row to a person: `owner` and the `user_data_fields` filters."""
		fields = {"owner"}
		for ref in self.frappe.get_hooks("user_data_fields") or ():
			if isinstance(ref, dict) and ref.get("doctype") == doctype:
				fields.add(ref.get("filter_by") or "owner")
		return fields

	def bound_to(self, doctype: str, user: str, name: str | None = None) -> bool:
		"""Whether a record of `doctype`, or the named record, belongs to the user."""
		if doctype == "User":
			return name in (None, user)
		if not self.frappe.db.exists("DocType", doctype):
			return False
		meta = self.frappe.get_meta(doctype)
		for field in sorted(self.person_fields(doctype)):
			if field != "owner" and not meta.has_field(field):
				continue
			filters = {field: user}
			if name is not None:
				filters["name"] = name
			if self.frappe.db.exists(doctype, filters):
				return True
		return False


class RetentionRules:
	"""Statutory retention rules declared by the installed apps in the `legal_retention_rules` hook."""

	def __init__(self, runtime: Any = None, rules: Iterable[Callable[[str, str], str | None]] | None = None):
		self._runtime = runtime
		self._rules = None if rules is None else tuple(rules)

	def _declared(self) -> tuple[Callable[[str, str], str | None], ...]:
		if self._rules is not None:
			return self._rules
		frappe = _runtime(self._runtime)
		return tuple(frappe.get_attr(path) for path in frappe.get_hooks(RETENTION_HOOK) or ())

	def basis(self, doctype: str, name: str) -> str | None:
		"""The legal basis of the first rule that keeps this record, or None."""
		for rule in self._declared():
			found = rule(doctype, name)
			if isinstance(found, str) and found.strip():
				return found.strip()
		return None


class ErasureResolver:
	"""Applies the order: legal hold, statutory retention, erasure."""

	def __init__(self, holds: LegalHoldStore, retention: RetentionRules) -> None:
		self.holds = holds
		self.retention = retention

	@classmethod
	def current(cls, runtime: Any = None) -> ErasureResolver:
		return cls(LegalHoldStore(runtime), RetentionRules(runtime))

	@staticmethod
	def _held(hold) -> ErasureDecision:
		return ErasureDecision(HOLD, "legal_hold", legal_hold=hold["name"])

	def for_record(self, doctype: str, name: str) -> ErasureDecision:
		holds = self.holds.for_record(doctype, name) or self.holds.for_doctype(doctype)
		if holds:
			return self._held(holds[0])
		if doctype == "User":
			person = self.holds.for_person(name)
			if person:
				return self._held(person[0])
		basis = self.retention.basis(doctype, name)
		if basis:
			return ErasureDecision(RETAIN, "statutory_retention", retention_basis=basis)
		return ErasureDecision(ERASE, "erasure")

	def for_person(self, user: str) -> ErasureDecision:
		"""Account deletion stops when the person, or a held record of the person, is on hold."""
		person = self.holds.for_person(user)
		if person:
			return self._held(person[0])
		for hold in self.holds.data_holds():
			name = hold["reference_name"] if hold["scope"] == RECORD else None
			if self.holds.bound_to(hold["reference_doctype"], user, name):
				return self._held(hold)
		return ErasureDecision(ERASE, "erasure")


class RecordErasure:
	"""Erases one record by the resolver's decision. Personal fields come from `privacy.masking`."""

	def __init__(self, resolver: ErasureResolver, runtime: Any = None) -> None:
		self.resolver = resolver
		self._runtime = runtime

	@classmethod
	def current(cls, runtime: Any = None) -> RecordErasure:
		return cls(ErasureResolver.current(runtime), runtime)

	@property
	def frappe(self) -> Any:
		return _runtime(self._runtime)

	def erase(self, doctype: str, name: str) -> dict[str, Any]:
		frappe = self.frappe
		if not frappe.has_permission(doctype, "delete", doc=name):
			frappe.throw(
				_translate(frappe, "You are not allowed to erase this record."), frappe.PermissionError
			)
		decision = self.resolver.for_record(doctype, name)
		answer = {"doctype": doctype, "name": name, **decision.as_dict(), "erased": False, "masked": []}
		if decision.action == RETAIN:
			answer["masked"] = self._mask(doctype, name)
		elif decision.action == ERASE:
			frappe.delete_doc(doctype, name)
			answer["erased"] = True
		return answer

	def personal_fields(self, doctype: str) -> list:
		meta = self.frappe.get_meta(doctype)
		return [df for df in meta.fields if masking.is_personal_field(df.fieldname, df.fieldtype, df.options)]

	def _mask(self, doctype: str, name: str) -> list[str]:
		"""The record stays. Its personal fields lose their value. Other fields keep theirs."""
		values = {
			df.fieldname: masking.REDACTED if df.fieldtype in TEXT_TYPES else None
			for df in self.personal_fields(doctype)
		}
		if values:
			# V-1 exception: a stored record under retention keeps its submitted state.
			# `set_value` changes only the personal fields and keeps the record's dates.
			self.frappe.db.set_value(doctype, name, values, update_modified=False)
		return sorted(values)


def has_manager_role(runtime: Any = None) -> bool:
	frappe = _runtime(runtime)
	return MANAGER_ROLE in (frappe.get_roles() or ())


def require_manager(runtime: Any = None) -> None:
	"""Only the legal hold manager places or releases a hold. Others get 403."""
	frappe = _runtime(runtime)
	if not has_manager_role(frappe):
		frappe.throw(
			_translate(frappe, "Only a legal hold manager can change a legal hold."), frappe.PermissionError
		)


def guard_trash(doc: Any, method: str | None = None) -> None:
	"""`on_trash` of every DocType: a record under legal hold is never deleted."""
	frappe = _runtime()
	doctype = getattr(doc, "doctype", None)
	if doctype == LEGAL_HOLD or getattr(frappe.flags, "in_install", False):
		return
	if getattr(frappe.flags, "in_migrate", False) or not frappe.db.table_exists(LEGAL_HOLD):
		return
	decision = ErasureResolver.current().for_record(doctype, doc.name)
	if decision.action == HOLD:
		frappe.throw(
			_translate(frappe, "This record is under legal hold and cannot be deleted."),
			frappe.PermissionError,
		)


def decide_for_person(user: str, runtime: Any = None) -> ErasureDecision:
	"""Public entry for account deletion: the erasure decision for every record of one person."""
	return ErasureResolver.current(runtime).for_person(user)


def erase_record(doctype: str, name: str, runtime: Any = None) -> dict[str, Any]:
	"""Public entry for one erasure request: hold, retain with masked personal fields, or delete."""
	return RecordErasure.current(runtime).erase(doctype, name)
