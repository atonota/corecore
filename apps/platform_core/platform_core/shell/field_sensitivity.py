# SPDX-License-Identifier: MIT
"""Sensitive identity field policy and role-based tail-digit masking for views and exports (CC-164)."""

import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import frappe

SENSITIVITY_CONFIG_KEY = "shell_field_sensitivity"
SENSITIVITY_HOOK_NAME = "shell_field_sensitivity"
DEFAULT_VISIBLE_TAIL_DIGITS = 2
MAX_VISIBLE_TAIL_DIGITS = 4
AUTONAME_FIELD_PART = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
SENSITIVITY_RULE_KEYS = frozenset(
	{"visible_tail_digits", "unmasked_roles", "mask_in_export", "export_tail_digits"}
)

_THIS_MODULE = sys.modules[__name__]
_bound_runtime: Any = None


def bind_runtime(runtime_module: Any) -> None:
	"""Bind the `session_locale` module so `patch.object(session_locale, "frappe", ...)` applies here."""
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
		loader = self._roles_loader or getattr(_active_frappe(), "get_roles", None)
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
		site_conf = getattr(_active_frappe(), "conf", None)
		if hasattr(site_conf, "get"):
			return site_conf.get(SENSITIVITY_CONFIG_KEY)
		return None

	def _read_enabled_module_policies(self) -> list[Mapping[str, Any]]:
		if self._config_reader is not None:
			return []
		active_runtime = _active_frappe()
		site_conf = getattr(active_runtime, "conf", None)
		enabled_apps = site_conf.get("sdk_enabled_apps") if hasattr(site_conf, "get") else None
		if not isinstance(enabled_apps, list) or not enabled_apps:
			return []
		get_installed = getattr(active_runtime, "get_installed_apps", None)
		get_hooks = getattr(active_runtime, "get_hooks", None)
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
