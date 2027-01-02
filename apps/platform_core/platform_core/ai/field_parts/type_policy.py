# SPDX-License-Identifier: MIT
"""Field type rules and the per-field AI policy of each site."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import frappe

from platform_core.ai import policy
from platform_core.ai.field_parts.meta import (
	_permitted,
	is_personal,
)

if TYPE_CHECKING:
	from frappe.model.meta import Meta

STANDARD_FIELDS = ("name", "owner", "creation", "modified", "modified_by", "docstatus", "idx")
FIELD_CATEGORIES = (
	"text",
	"number",
	"boolean",
	"choice",
	"temporal",
	"reference",
	"table",
	"structured",
	"attachment",
	"secret",
	"unknown",
)


@dataclass(frozen=True, slots=True)
class FieldTypeRule:
	"""Classification and default capabilities of one Frappe field type."""

	category: str
	read_capabilities: tuple[str, ...]
	write_capabilities: tuple[str, ...]
	approved: bool


@dataclass(frozen=True, slots=True)
class FieldAiPolicy:
	"""Effective AI policy assigned to one DocType field for the current request."""

	category: str
	capabilities: tuple[str, ...]
	approved: bool
	outbound_allowed: bool


_EDITABLE_TEXT_RULE = FieldTypeRule("text", ("read", "filter", "summarize", "translate"), ("draft",), True)
_READ_ONLY_TEXT_RULE = FieldTypeRule("text", ("read", "filter", "summarize", "translate"), (), True)
_NUMBER_RULE = FieldTypeRule("number", ("read", "filter", "aggregate"), ("calculate",), True)
_BOOLEAN_RULE = FieldTypeRule("boolean", ("read", "filter"), ("propose",), True)
_CHOICE_RULE = FieldTypeRule("choice", ("read", "filter", "classify"), ("propose",), True)
_TEMPORAL_RULE = FieldTypeRule("temporal", ("read", "filter"), ("propose",), True)
_REFERENCE_RULE = FieldTypeRule("reference", ("read", "filter"), ("propose",), True)
_TABLE_RULE = FieldTypeRule("table", ("read",), ("propose",), True)
_STRUCTURED_RULE = FieldTypeRule("structured", ("read",), ("propose",), True)
_ATTACHMENT_RULE = FieldTypeRule("attachment", ("read",), (), True)
_SECRET_RULE = FieldTypeRule("secret", (), (), False)
_UNKNOWN_RULE = FieldTypeRule("unknown", (), (), False)

DEFAULT_FIELD_TYPE_RULES: dict[str, FieldTypeRule] = {
	**dict.fromkeys(
		(
			"Data",
			"Small Text",
			"Text",
			"Long Text",
			"Text Editor",
			"Markdown Editor",
			"HTML Editor",
			"Code",
			"Autocomplete",
			"Phone",
			"Barcode",
			"Color",
			"Icon",
		),
		_EDITABLE_TEXT_RULE,
	),
	"Read Only": _READ_ONLY_TEXT_RULE,
	**dict.fromkeys(("Int", "Long Int", "Float", "Currency", "Percent", "Rating"), _NUMBER_RULE),
	"Check": _BOOLEAN_RULE,
	"Select": _CHOICE_RULE,
	**dict.fromkeys(("Date", "Datetime", "Time", "Duration"), _TEMPORAL_RULE),
	**dict.fromkeys(("Link", "Dynamic Link"), _REFERENCE_RULE),
	**dict.fromkeys(("Table", "Table MultiSelect"), _TABLE_RULE),
	"JSON": _STRUCTURED_RULE,
	**dict.fromkeys(("Attach", "Attach Image"), _ATTACHMENT_RULE),
	"Password": _SECRET_RULE,
}


class FieldTypeClassifier:
	"""Classify Frappe fields by fieldtype; unrecognized types fail closed as unknown."""

	def __init__(self, rules: dict[str, FieldTypeRule] | None = None):
		if rules is not None and not isinstance(rules, dict):
			raise TypeError("FieldTypeClassifier rules must be a dictionary.")
		self._rules = dict(DEFAULT_FIELD_TYPE_RULES if rules is None else rules)

	def classify(self, fieldtype: str | None) -> FieldTypeRule:
		if not isinstance(fieldtype, str):
			return _UNKNOWN_RULE
		cleaned_type = fieldtype.strip()
		if not cleaned_type:
			return _UNKNOWN_RULE
		return self._rules.get(cleaned_type, _UNKNOWN_RULE)


def _enabled(flag: object) -> bool:
	return flag is True or (type(flag) is int and flag == 1)


class SiteFieldApprovalPolicy:
	"""Resolve per-site DocType field approvals; undefined fields on governed DocTypes fail closed."""

	def __init__(self, config_reader=None):
		if config_reader is not None and not callable(config_reader):
			raise TypeError("SiteFieldApprovalPolicy config_reader must be callable.")
		self._config_reader = config_reader

	def _read_configured_policies(self) -> Any:
		if self._config_reader is not None:
			return self._config_reader()
		site_conf = getattr(frappe, "conf", None)
		if isinstance(site_conf, dict) or hasattr(site_conf, "get"):
			return site_conf.get("ai_field_policies")
		return None

	def grant(self, doctype: str, fieldname: str) -> tuple[bool, frozenset[str] | None]:
		configured = self._read_configured_policies()
		if configured is None:
			return True, None
		if not isinstance(configured, dict):
			return False, frozenset()
		if doctype in configured:
			doctype_policy = configured[doctype]
		elif "*" in configured:
			doctype_policy = configured["*"]
		else:
			return True, None
		return self._resolve_entry(doctype_policy, fieldname)

	@staticmethod
	def _resolve_entry(doctype_policy: Any, fieldname: str) -> tuple[bool, frozenset[str] | None]:
		if not isinstance(fieldname, str) or not fieldname:
			return False, frozenset()
		if isinstance(doctype_policy, (list, tuple, set, frozenset)):
			if all(isinstance(entry, str) for entry in doctype_policy) and fieldname in doctype_policy:
				return True, None
			return False, frozenset()
		if not isinstance(doctype_policy, dict) or fieldname not in doctype_policy:
			return False, frozenset()
		field_entry = doctype_policy[fieldname]
		if field_entry is True:
			return True, None
		if field_entry is False or field_entry is None:
			return False, frozenset()
		if isinstance(field_entry, (list, tuple, set, frozenset)):
			if not all(isinstance(cap, str) for cap in field_entry):
				return False, frozenset()
			allowed_caps = frozenset(field_entry)
			return bool(allowed_caps), allowed_caps
		if isinstance(field_entry, dict):
			if not _enabled(field_entry.get("approved", True)) or not _enabled(
				field_entry.get("outbound_allowed", True)
			):
				return False, frozenset()
			declared_caps = field_entry.get("capabilities")
			if declared_caps is None:
				return True, None
			if isinstance(declared_caps, (list, tuple, set, frozenset)) and all(
				isinstance(cap, str) for cap in declared_caps
			):
				allowed_caps = frozenset(declared_caps)
				return bool(allowed_caps), allowed_caps
		return False, frozenset()


class FieldPolicyService:
	"""Assign per-field AI capabilities and enforce fail-closed outbound transfer."""

	def __init__(self, classifier: FieldTypeClassifier, approvals: SiteFieldApprovalPolicy):
		if classifier is None or not callable(getattr(classifier, "classify", None)):
			raise TypeError("FieldPolicyService requires a classifier with classify(fieldtype).")
		if approvals is None or not callable(getattr(approvals, "grant", None)):
			raise TypeError("FieldPolicyService requires an approval policy with grant(doctype, fieldname).")
		self.classifier = classifier
		self.approvals = approvals

	def assign(
		self,
		doctype: str,
		field,
		*,
		can_read_field: bool,
		can_write_field: bool,
		write_open: bool = True,
	) -> FieldAiPolicy:
		if policy.is_secret_field(field):
			return FieldAiPolicy("secret", (), False, False)
		rule = self.classifier.classify(getattr(field, "fieldtype", None))
		if not rule.approved:
			return FieldAiPolicy(rule.category, (), False, False)
		if not _enabled(getattr(field, "ai_approved", True)) or not _enabled(
			getattr(field, "ai_outbound", True)
		):
			return FieldAiPolicy(rule.category, (), False, False)
		fieldname = getattr(field, "fieldname", None) or ""
		granted, cap_filter = self.approvals.grant(doctype, fieldname)
		if not granted:
			return FieldAiPolicy(rule.category, (), False, False)
		if not can_read_field:
			return FieldAiPolicy(rule.category, (), True, False)

		personal = is_personal(field)
		permitted_caps = [
			cap for cap in rule.read_capabilities if not (personal and cap in ("filter", "summarize", "translate"))
		]
		if can_write_field and write_open and not bool(getattr(field, "read_only", False)):
			permitted_caps.extend(rule.write_capabilities)
		if cap_filter is not None:
			permitted_caps = [cap for cap in permitted_caps if cap in cap_filter]
		if "read" not in permitted_caps:
			return FieldAiPolicy(rule.category, (), False, False)
		return FieldAiPolicy(rule.category, tuple(permitted_caps), True, True)

	def allows_summary(self, meta: "Meta", field) -> bool:
		assigned = self.assign(
			meta.name,
			field,
			can_read_field=field.fieldname in _permitted(meta, "read", None),
			can_write_field=False,
		)
		return assigned.outbound_allowed and "summarize" in assigned.capabilities

	def allows_translation(self, meta: "Meta", field) -> bool:
		assigned = self.assign(
			meta.name,
			field,
			can_read_field=field.fieldname in _permitted(meta, "read", None),
			can_write_field=False,
		)
		return assigned.outbound_allowed and "translate" in assigned.capabilities

	def allows_outbound(self, doctype: str, field) -> bool:
		return self.assign(doctype, field, can_read_field=True, can_write_field=False).outbound_allowed

	def allows_write(self, doctype: str, field) -> bool:
		assigned = self.assign(doctype, field, can_read_field=True, can_write_field=True)
		rule = self.classifier.classify(getattr(field, "fieldtype", None))
		return bool(set(rule.write_capabilities).intersection(assigned.capabilities))


def field_policy_service() -> FieldPolicyService:
	"""Build the production field policy service with its injected collaborators."""
	return FieldPolicyService(FieldTypeClassifier(), SiteFieldApprovalPolicy())
