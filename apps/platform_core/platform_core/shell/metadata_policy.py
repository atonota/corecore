"""Site configuration and trusted request scope for metadata disclosure."""

import re
from dataclasses import dataclass, field

import frappe

from platform_core.shell.field_purpose import parse_purpose_set

MOBILE_ROUTE_PREFIX = "/api/method/platform_core.api.mobile."
INSTALLATION_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")


@dataclass
class MetadataPolicy:
	mobile_doctypes: set[str] = field(default_factory=set)
	restricted_doctypes: set[str] = field(default_factory=set)
	restricted_fields: dict[str, set[str]] = field(default_factory=dict)
	field_purposes: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)
	purpose_errors: list[str] = field(default_factory=list)
	mobile_errors: list[str] = field(default_factory=list)
	errors: list[str] = field(default_factory=list)

	def allows_mobile(self, doctype: str) -> bool:
		return doctype in self.mobile_doctypes and doctype not in self.restricted_doctypes


def load_metadata_policy() -> MetadataPolicy:
	policy = MetadataPolicy()
	for key, target in (
		("shell_mobile_doctypes", policy.mobile_doctypes),
		("shell_restricted_doctypes", policy.restricted_doctypes),
	):
		errors = policy.mobile_errors if key == "shell_mobile_doctypes" else policy.errors
		names = frappe.conf.get(key, [])
		if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
			errors.append(
				frappe._("{0} must be an array of DocType names.", context="shell.metadata").format(key)
			)
			continue
		for name in names:
			if frappe.db.exists("DocType", name, cache=True) == name:
				target.add(name)
			else:
				errors.append(
					frappe._("{0} contains an unknown DocType: {1}", context="shell.metadata").format(
						key, name
					)
				)

	configured_fields = frappe.conf.get("shell_restricted_fields", {})
	if not isinstance(configured_fields, dict):
		policy.errors.append(
			frappe._(
				"shell_restricted_fields must map DocType names to field names.", context="shell.metadata"
			)
		)
	else:
		for doctype, names in configured_fields.items():
			if not isinstance(doctype, str) or frappe.db.exists("DocType", doctype, cache=True) != doctype:
				policy.errors.append(
					frappe._(
						"shell_restricted_fields contains an unknown DocType: {0}", context="shell.metadata"
					).format(doctype)
				)
				continue
			if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
				policy.errors.append(
					frappe._(
						"shell_restricted_fields entry for {0} must be an array of field names.",
						context="shell.metadata",
					).format(doctype)
				)
				continue
			known = {item.fieldname for item in frappe.get_meta(doctype).fields}
			policy.restricted_fields[doctype] = set(names) & known
			for unknown in sorted(set(names) - known):
				policy.errors.append(
					frappe._(
						"shell_restricted_fields contains an unknown field: {0}.{1}", context="shell.metadata"
					).format(doctype, unknown)
				)

	_load_field_purposes(policy)
	return policy


def _load_field_purposes(policy: MetadataPolicy) -> None:
	configured_purposes = frappe.conf.get("shell_field_purposes", {})
	if configured_purposes is None:
		return
	if not isinstance(configured_purposes, dict):
		message = frappe._(
			"shell_field_purposes must map DocType names to field purpose rules.",
			context="shell.metadata",
		)
		policy.purpose_errors.append(message)
		policy.errors.append(message)
		return
	for doctype, rules_by_field in configured_purposes.items():
		if not isinstance(doctype, str) or (
			doctype != "*" and frappe.db.exists("DocType", doctype, cache=True) != doctype
		):
			message = frappe._(
				"shell_field_purposes contains an unknown DocType: {0}", context="shell.metadata"
			).format(doctype)
			policy.purpose_errors.append(message)
			policy.errors.append(message)
			continue
		if not isinstance(rules_by_field, dict):
			message = frappe._(
				"shell_field_purposes entry for {0} must map field names to purpose lists.",
				context="shell.metadata",
			).format(doctype)
			policy.purpose_errors.append(message)
			policy.errors.append(message)
			continue
		known_fields = (
			None
			if doctype == "*"
			else {field_entry.fieldname for field_entry in frappe.get_meta(doctype).fields}
		)
		resolved_for_doctype: dict[str, frozenset[str]] = {}
		for fieldname, declared_rule in rules_by_field.items():
			if not isinstance(fieldname, str) or not fieldname or (
				known_fields is not None and fieldname not in known_fields
			):
				message = frappe._(
					"shell_field_purposes contains an unknown field: {0}.{1}", context="shell.metadata"
				).format(doctype, fieldname)
				policy.purpose_errors.append(message)
				policy.errors.append(message)
				continue
			parsed_purposes = parse_purpose_set(declared_rule)
			if parsed_purposes is None:
				message = frappe._(
					"shell_field_purposes entry for {0}.{1} must list valid read purposes.",
					context="shell.metadata",
				).format(doctype, fieldname)
				policy.purpose_errors.append(message)
				policy.errors.append(message)
				continue
			resolved_for_doctype[fieldname] = parsed_purposes
		policy.field_purposes[doctype] = resolved_for_doctype


def validate_mobile_policy() -> dict:
	"""Report invalid metadata policy entries through the local Bench command."""
	policy = load_metadata_policy()
	errors = policy.errors + policy.mobile_errors
	return {"valid": not errors, "errors": errors}


def verified_mobile_request(user: str) -> bool:
	identity = getattr(frappe.local, "mobile_identity", None)
	if not isinstance(identity, dict):
		return False
	installation = identity.get("installation")
	sid = identity.get("sid")
	request = getattr(frappe.local, "request", None)
	return bool(
		identity.get("account") == user
		and identity.get("scope") == "mobile"
		and identity.get("site") == frappe.local.site
		and isinstance(installation, str)
		and INSTALLATION_PATTERN.fullmatch(installation)
		and isinstance(sid, str)
		and sid.strip()
		and request
		and request.path.startswith(MOBILE_ROUTE_PREFIX)
	)
