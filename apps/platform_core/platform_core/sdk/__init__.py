# SPDX-License-Identifier: MIT
"""Site-specific module and field contracts for Frappe applications."""

import re
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Extension:
	app: str
	name: str
	actions: tuple[str, ...]
	version: str
	module_class: str = ""


_NAME = re.compile("[a-z][a-z0-9_]*")


class Module:
	"""Public interface of a module class. Only methods named in `actions` are callable from outside."""

	actions: tuple[str, ...] = ()

	def permitted(self, action: str) -> bool:
		"""Subclasses check user and record permissions on the server. The default answer is no."""
		return False

	@classmethod
	def interface(cls) -> frozenset[str]:
		return _public_actions(cls)

	def call(self, action: str, *args, **kwargs):
		return _authorized_method(self, action)(*args, **kwargs)


def _public_actions(cls: type[Module]) -> frozenset[str]:
	names = tuple(cls.actions) if isinstance(cls.actions, (tuple, list)) else ()
	return frozenset(
		name
		for name in names
		if isinstance(name, str) and _NAME.fullmatch(name) and name not in _RESERVED
		and callable(getattr(cls, name, None))
	)


def _authorized_method(instance: Module, action: str) -> Callable:
	if not isinstance(action, str) or action not in _public_actions(type(instance)):
		raise PermissionError(action)
	if instance.permitted(action) is not True:
		raise PermissionError(action)
	return getattr(instance, action)


_RESERVED = frozenset(name for name in dir(Module) if not name.startswith("_"))


class Registry:
	"""Build a per-request registry from installed applications only."""

	def __init__(self, installed: set[str], enabled: set[str], loader: Callable[[str], type] | None = None):
		self._allowed = installed & enabled
		self._entries: dict[str, Extension] = {}
		self._loader = loader

	def register(self, entry: Extension) -> None:
		if entry.app not in self._allowed:
			raise PermissionError(entry.app)
		if not isinstance(entry.version, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", entry.version):
			raise ValueError("Modül sürümü gerekli")
		if not all(isinstance(key, str) and _NAME.fullmatch(key) for key in (entry.app, entry.name, *entry.actions)):
			raise ValueError(entry.name)
		if not isinstance(entry.module_class, str) or (
			entry.module_class and not re.fullmatch(rf"{entry.app}(?:\.[a-z_][a-z0-9_]*)+\.[A-Za-z_][A-Za-z0-9_]*", entry.module_class)
		):
			raise ValueError(entry.name)
		key = f"{entry.app}.{entry.name}"
		if key in self._entries or not entry.actions or len(entry.actions) != len(set(entry.actions)):
			raise ValueError(key)
		self._entries[key] = entry

	def resolve(self, key: str, action: str, permitted: Callable[[str, str], bool]) -> Extension:
		entry = self._entries.get(key)
		if not entry or action not in entry.actions or permitted(key, action) is not True:
			raise PermissionError(key)
		return entry

	def check_permission(self, key: str, action: str) -> Callable:
		"""Check the registered hook, class action list and current user's permission together."""
		entry = self._entries.get(key)
		if not entry or action not in entry.actions or not entry.module_class or self._loader is None:
			raise PermissionError(key)
		module_class = self._loader(entry.module_class)
		if not isinstance(module_class, type) or not issubclass(module_class, Module):
			raise PermissionError(key)
		return _authorized_method(module_class(), action)

	def catalog(self) -> tuple[Extension, ...]:
		return tuple(self._entries[k] for k in sorted(self._entries))

	@classmethod
	def current(cls):
		import frappe

		enabled = frappe.conf.get("sdk_enabled_apps")
		registry = cls(
			set(frappe.get_installed_apps()), set(enabled) if isinstance(enabled, list) else set(),
			lambda path: frappe.get_attr(path),
		)
		for app in sorted(registry._allowed):
			for module_hook in frappe.get_hooks("sdk_modules", app_name=app) or []:
				if not isinstance(module_hook, dict) or not isinstance(module_hook.get("actions"), (list, tuple)):
					raise ValueError("Geçersiz modül tanımı")
				registry.register(Extension(app, module_hook["name"], tuple(module_hook["actions"]),
					module_hook.get("version", ""), module_hook.get("module_class", "")))
		return registry


TEXT_SUGGEST_TYPES = frozenset({"Data", "Small Text", "Text"})
REFERENCE_SUGGEST_TYPES = frozenset({"Link", "Dynamic Link"})
SUGGEST_FIELD_TYPES = TEXT_SUGGEST_TYPES | REFERENCE_SUGGEST_TYPES


@dataclass(frozen=True, slots=True)
class FieldPolicy:
	readable: frozenset[str]
	writable: frozenset[str]
	allowed: frozenset[str]

	def describe(self, field, sensitive: bool) -> dict | None:
		"""Return an authorised field descriptor without record values."""
		name = getattr(field, "fieldname", None)
		if (
			not isinstance(name, str)
			or not name
			or name not in self.readable
			or bool(getattr(field, "hidden", False))
			or bool(getattr(field, "mask", False))
			or sensitive
		):
			return None
		editable = name in self.writable and not bool(getattr(field, "read_only", False))
		suggest = (
			editable
			and name in self.allowed
			and getattr(field, "fieldtype", None) in SUGGEST_FIELD_TYPES
		)
		return {"field": name, "editable": bool(editable), "mode": "suggest" if suggest else "manual"}


class DocumentSchemaService:
	"""Build field descriptors from server document permissions without exposing record values."""

	def __init__(self, field_rules, policy_rules):
		for required_method in ("get_meta", "readable", "writable", "is_personal"):
			if not callable(getattr(field_rules, required_method, None)):
				raise TypeError(f"DocumentSchemaService requires field_rules.{required_method}.")
		for required_method in ("is_closed_by_app", "is_framework_doctype", "is_secret_field"):
			if not callable(getattr(policy_rules, required_method, None)):
				raise TypeError(f"DocumentSchemaService requires policy_rules.{required_method}.")
		self.field_rules = field_rules
		self.policy_rules = policy_rules

	def build(self, doc) -> list[dict]:
		import frappe

		kind = getattr(doc, "doctype", None)
		session_user = getattr(getattr(frappe, "session", None), "user", None)
		blocked = (
			self.policy_rules.READ_BLOCKED
			| self.policy_rules.WRITE_BLOCKED
			| self.policy_rules.ADMIN_DOCTYPES
		)
		if (
			not session_user
			or session_user == "Guest"
			or not isinstance(kind, str)
			or not kind
			or kind in blocked
		):
			return []
		if not frappe.has_permission(kind, ptype="read", doc=doc):
			return []
		meta = self.field_rules.get_meta(kind)
		if (
			self.policy_rules.is_closed_by_app(kind)
			or self.policy_rules.is_framework_doctype(meta)
			or bool(getattr(meta, "istable", False))
		):
			return []
		writable_names = (
			set(self.field_rules.writable(meta))
			if frappe.has_permission(kind, ptype="write", doc=doc)
			else set()
		)
		readable_names = set(self.field_rules.readable(meta))
		masked_finder = getattr(meta, "get_masked_fields", None)
		if callable(masked_finder):
			readable_names -= {getattr(entry, "fieldname", None) for entry in (masked_finder() or ())}
		site_conf = getattr(frappe, "conf", None)
		config = (site_conf.get("sdk_ai_fields") if hasattr(site_conf, "get") else None) or {}
		allowed = config.get(kind, []) if isinstance(config, dict) else []
		rules = FieldPolicy(
			frozenset(readable_names),
			frozenset(writable_names),
			frozenset(allowed) if isinstance(allowed, (list, tuple, set, frozenset)) else frozenset(),
		)
		nodes = []
		for field in getattr(meta, "fields", ()):
			is_sensitive = (
				bool(getattr(field, "mask", False))
				or self.policy_rules.is_secret_field(field)
				or self.field_rules.is_personal(field)
			)
			node = rules.describe(field, is_sensitive)
			if node:
				nodes.append(node)
		return nodes


def schema(doc) -> list[dict]:
	"""Read permissions from the server document, never from the client."""
	from platform_core.ai import fields, policy

	return DocumentSchemaService(fields, policy).build(doc)


def _meta_field(doc, fieldname: str):
	from platform_core.ai import fields

	meta = fields.get_meta(doc.doctype)
	return next((entry for entry in meta.fields if entry.fieldname == fieldname), None)


def _is_suggestable_field(doc, fieldname: str, allowed_types: frozenset[str]) -> bool:
	if not isinstance(fieldname, str) or not any(
		node["mode"] == "suggest" and node["field"] == fieldname for node in schema(doc)
	):
		return False
	field = _meta_field(doc, fieldname)
	return field is not None and getattr(field, "fieldtype", None) in allowed_types


def preview(doc, reply: dict, expected_version: str) -> dict:
	"""Preview the output. The existing suggestion flow handles approval and persistence."""
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	if not expected_version or str(doc.modified) != expected_version:
		raise ValueError("Kayıt değişti")
	if not isinstance(reply, dict):
		raise ValueError("Geçersiz öneri")
	keys = set(reply)
	if keys == {"field", "text"}:
		text = reply["text"]
		if not isinstance(text, str) or not text.strip() or len(text) > 4096:
			raise ValueError("Geçersiz metin")
		fieldname = reply["field"]
		if _is_suggestable_field(doc, fieldname, TEXT_SUGGEST_TYPES):
			return {
				"type": "text-preview",
				"field": fieldname,
				"text": text,
				"version": expected_version,
			}
		raise PermissionError("Alan öneriye kapalı")
	if keys == {"field", "record"}:
		record_id = reply["record"]
		if not isinstance(record_id, str) or not record_id.strip() or len(record_id) > 140:
			raise ValueError("Geçersiz kayıt")
		fieldname = reply["field"]
		if not _is_suggestable_field(doc, fieldname, REFERENCE_SUGGEST_TYPES):
			raise PermissionError("Alan öneriye kapalı")
		try:
			target_doctype, candidates = fields.reference_suggestion_service().accessible_candidates(
				doc, fieldname
			)
		except ToolDenied as denial:
			raise PermissionError("Alan öneriye kapalı") from denial
		allowed_ids = {candidate.record_id for candidate in candidates}
		if not target_doctype or record_id not in allowed_ids:
			raise PermissionError("İlişkili kayıt erişilebilir değil")
		return {
			"type": "reference-preview",
			"field": fieldname,
			"target": target_doctype,
			"record": record_id,
			"version": expected_version,
		}
	raise ValueError("Geçersiz öneri")


def suggest_reference(doc, fieldname: str, *, selector=None) -> dict:
	"""Suggest an accessible target record for a Link or Dynamic Link field without saving."""
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	if not _is_suggestable_field(doc, fieldname, REFERENCE_SUGGEST_TYPES):
		raise PermissionError("Alan öneriye kapalı")
	service = fields.reference_suggestion_service(selector)
	version = str(getattr(doc, "modified", "") or "")
	if service.selector is not None:
		try:
			suggestion = service.suggest(doc, fieldname)
		except ToolDenied as denial:
			raise PermissionError("Alan öneriye kapalı") from denial
		if suggestion is not None and _is_suggestable_field(doc, fieldname, REFERENCE_SUGGEST_TYPES):
			return {
				"type": "reference-suggestion",
				"field": suggestion.fieldname,
				"target": suggestion.target_doctype,
				"record": suggestion.record_id,
				"candidates": list(suggestion.candidates),
				"approval_required": True,
				"version": version,
			}
	if not _is_suggestable_field(doc, fieldname, REFERENCE_SUGGEST_TYPES):
		raise PermissionError("Alan öneriye kapalı")
	try:
		target_doctype, candidates = service.accessible_candidates(doc, fieldname)
	except ToolDenied as denial:
		raise PermissionError("Alan öneriye kapalı") from denial
	return {
		"type": "reference-suggestion",
		"field": fieldname,
		"target": target_doctype,
		"record": None,
		"candidates": [candidate.record_id for candidate in candidates],
		"approval_required": True,
		"version": version,
	}
