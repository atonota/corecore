# SPDX-License-Identifier: MIT
"""Purpose-scoped field read policy enforced separately from record access (CC-88)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

import frappe
from frappe.model import NO_VALUE_FIELDS

DISPLAY_PURPOSE = "display"
EXPORT_PURPOSE = "export"
KNOWN_PURPOSES = frozenset({DISPLAY_PURPOSE, EXPORT_PURPOSE})
PURPOSE_CONFIG_KEY = "shell_field_purposes"
STANDARD_SYSTEM_FIELDS = frozenset(
	{"name", "creation", "modified", "idx", "parent", "parenttype", "parentfield"}
)


def parse_purpose_set(declared_rule: object) -> frozenset[str] | None:
	"""Parse a field's declared read purposes; return None when malformed."""
	if isinstance(declared_rule, dict):
		if set(declared_rule) != {"purposes"}:
			return None
		raw_entries = declared_rule["purposes"]
	elif isinstance(declared_rule, (list, tuple, set, frozenset)):
		raw_entries = declared_rule
	else:
		return None
	purposes: set[str] = set()
	for purpose_name in raw_entries:
		if not isinstance(purpose_name, str) or purpose_name not in KNOWN_PURPOSES:
			return None
		purposes.add(purpose_name)
	return frozenset(purposes)


def _read_field_property(field: object, property_name: str) -> object:
	if isinstance(field, Mapping):
		return field.get(property_name)
	getter = getattr(field, "get", None)
	if callable(getter):
		return getter(property_name)
	return getattr(field, property_name, None)


class FieldPurposePolicy(Protocol):
	"""Collaborator supplying the allowed read purposes declared for one DocType field."""

	def allowed_purposes(self, doctype: str, field: object) -> frozenset[str]: ...


class RecordReadAccess(Protocol):
	"""Collaborator verifying DocType and record read access on the active company site."""

	def can_read_record(self, doctype: str, user: str, record: object = None) -> bool: ...


class SiteFieldPurposePolicy:
	"""Read allowed field operations from DocField declarations and site configuration."""

	def __init__(self, config_reader: Callable[[], object] | None = None) -> None:
		if config_reader is not None and not callable(config_reader):
			raise TypeError("SiteFieldPurposePolicy config_reader must be callable.")
		self._config_reader = config_reader

	def _read_configured_map(self) -> object:
		if self._config_reader is not None:
			return self._config_reader()
		site_conf = getattr(frappe, "conf", None)
		if isinstance(site_conf, Mapping) or hasattr(site_conf, "get"):
			return site_conf.get(PURPOSE_CONFIG_KEY)
		return None

	def allowed_purposes(self, doctype: str, field: object) -> frozenset[str]:
		if not isinstance(doctype, str) or not doctype.strip() or field is None:
			return frozenset()
		fieldname = _read_field_property(field, "fieldname")
		fieldtype = _read_field_property(field, "fieldtype")
		if not isinstance(fieldname, str) or not fieldname or fieldtype == "Password":
			return frozenset()

		field_declared = _read_field_property(field, "read_purposes")
		field_purposes: frozenset[str] | None = None
		if field_declared is not None:
			field_purposes = parse_purpose_set(field_declared)
			if field_purposes is None:
				return frozenset()

		configured = self._read_configured_map()
		site_purposes: frozenset[str] | None = None
		if configured is not None:
			if not isinstance(configured, Mapping):
				return frozenset()
			doctype_rules = configured.get(doctype)
			if doctype_rules is None and "*" in configured:
				doctype_rules = configured.get("*")
			if doctype_rules is not None:
				if not isinstance(doctype_rules, Mapping):
					return frozenset()
				if fieldname in doctype_rules:
					site_purposes = parse_purpose_set(doctype_rules[fieldname])
					if site_purposes is None:
						return frozenset()

		if field_purposes is None and site_purposes is None:
			return KNOWN_PURPOSES
		if field_purposes is not None and site_purposes is not None:
			return field_purposes & site_purposes
		return field_purposes if field_purposes is not None else site_purposes


class FrappeRecordReadAccess:
	"""Check user, DocType and record read permission on the active site."""

	def can_read_record(self, doctype: str, user: str, record: object = None) -> bool:
		session = getattr(frappe, "session", None)
		session_user = getattr(session, "user", None)
		if not user or user == "Guest" or user != session_user:
			return False
		if not isinstance(doctype, str) or not doctype.strip():
			return False
		if not frappe.has_permission(doctype, "read", user=user):
			return False
		if record is not None and not frappe.has_permission(doctype, "read", doc=record, user=user):
			return False
		return True


class FieldPurposeGuard:
	"""Check operation purpose against the field policy separately from record access."""

	def __init__(self, policy: FieldPurposePolicy, record_access: RecordReadAccess) -> None:
		if policy is None or not callable(getattr(policy, "allowed_purposes", None)):
			raise TypeError(
				"FieldPurposeGuard requires a policy with allowed_purposes(doctype, field)."
			)
		if record_access is None or not callable(getattr(record_access, "can_read_record", None)):
			raise TypeError(
				"FieldPurposeGuard requires record_access with can_read_record(doctype, user, record)."
			)
		self._policy = policy
		self._record_access = record_access

	def validate_purpose(self, purpose: str) -> str:
		if not isinstance(purpose, str) or purpose not in KNOWN_PURPOSES:
			frappe.throw(
				frappe._("A valid read purpose is required.", context="shell.metadata"),
				frappe.ValidationError,
			)
		return purpose

	def require_record_access(self, doctype: str, user: str, record: object = None) -> None:
		if not self._record_access.can_read_record(doctype, user, record):
			frappe.throw(frappe._("Permission denied"), frappe.PermissionError)

	def allows_field(self, doctype: str, field: object, purpose: str) -> bool:
		if not isinstance(purpose, str) or purpose not in KNOWN_PURPOSES:
			return False
		return purpose in self._policy.allowed_purposes(doctype, field)

	def permitted_fieldnames(self, meta, field_names: set[str], purpose: str) -> set[str]:
		self.validate_purpose(purpose)
		doctype_name = getattr(meta, "name", "") or ""
		fields_by_name = {
			entry.fieldname: entry
			for entry in getattr(meta, "fields", ())
			if getattr(entry, "fieldname", None)
		}
		allowed: set[str] = set()
		for fieldname in field_names:
			if fieldname in STANDARD_SYSTEM_FIELDS:
				allowed.add(fieldname)
				continue
			field_entry = fields_by_name.get(fieldname)
			if field_entry is None:
				continue
			if getattr(field_entry, "fieldtype", None) in NO_VALUE_FIELDS:
				allowed.add(fieldname)
				continue
			if self.allows_field(doctype_name, field_entry, purpose):
				allowed.add(fieldname)
		return allowed

	def project_record(
		self,
		meta,
		record_values: Mapping[str, object],
		readable_fields: set[str],
		user: str,
		*,
		purpose: str,
		record: object = None,
	) -> dict[str, object]:
		self.validate_purpose(purpose)
		self.require_record_access(getattr(meta, "name", ""), user, record=record)
		allowed_names = self.permitted_fieldnames(meta, readable_fields, purpose)
		return {
			fieldname: cell_value
			for fieldname, cell_value in record_values.items()
			if fieldname in allowed_names
		}


def field_purpose_guard(
	config_reader: Callable[[], object] | None = None,
) -> FieldPurposeGuard:
	"""Build the production purpose guard with its constructor-injected collaborators."""
	return FieldPurposeGuard(
		SiteFieldPurposePolicy(config_reader=config_reader),
		FrappeRecordReadAccess(),
	)
