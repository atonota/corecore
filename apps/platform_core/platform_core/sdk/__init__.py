# SPDX-License-Identifier: MIT
"""Site-specific module and field contracts for Frappe applications."""

import re
from dataclasses import dataclass
from typing import Callable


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
		name = field.fieldname
		if not name or name not in self.readable or field.hidden or sensitive:
			return None
		editable = name in self.writable and not field.read_only
		suggest = editable and name in self.allowed and field.fieldtype in SUGGEST_FIELD_TYPES
		return {"field": name, "editable": bool(editable), "mode": "suggest" if suggest else "manual"}


def schema(doc) -> list[dict]:
	"""Read permissions from the server document, never from the client."""
	import frappe
	from platform_core.ai import fields, policy

	kind = doc.doctype
	if frappe.session.user == "Guest" or kind in policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES:
		return []
	if not frappe.has_permission(kind, ptype="read", doc=doc):
		return []
	meta = fields.get_meta(kind)
	if policy.is_closed_by_app(kind) or policy.is_framework_doctype(meta) or meta.istable:
		return []
	writable = fields.writable(meta) if frappe.has_permission(kind, ptype="write", doc=doc) else set()
	config = frappe.conf.get("sdk_ai_fields") or {}
	allowed = config.get(kind, []) if isinstance(config, dict) else []
	rules = FieldPolicy(frozenset(fields.readable(meta)), frozenset(writable),
		frozenset(allowed) if isinstance(allowed, list) else frozenset())
	nodes = []
	for field in meta.fields:
		node = rules.describe(field, policy.is_secret_field(field) or fields.is_personal(field))
		if node:
			nodes.append(node)
	return nodes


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
	if keys == {"table", "row", "field", "record"}:
		return _preview_cell_reference(doc, reply, expected_version)
	raise ValueError("Geçersiz öneri")


def _cell_address(doc, table: str, row: str, fieldname: str):
	"""Check the site allow list for a child cell and fix it by table, row identity and field."""
	from platform_core.ai import fields

	if not all(isinstance(part, str) and part.strip() and len(part) <= 140 for part in (table, row, fieldname)):
		raise ValueError("Geçersiz hücre")
	if not _is_suggestable_cell(doc, table, fieldname):
		raise PermissionError("Alan öneriye kapalı")
	return fields.CellAddress(table=table, row=row, field=fieldname)


def _is_suggestable_cell(doc, table: str, fieldname: str) -> bool:
	"""A cell opens to suggestions only when the site lists it as `table.field` for the parent DocType."""
	import frappe

	if not any(node["field"] == table and node["editable"] for node in schema(doc)):
		return False
	config = frappe.conf.get("sdk_ai_fields") or {}
	allowed = config.get(doc.doctype, []) if isinstance(config, dict) else []
	return isinstance(allowed, list) and f"{table}.{fieldname}" in allowed


def _cell_denial(denial) -> Exception:
	if getattr(denial, "code", None) == "not_found":
		return LookupError("Hedef satır bulunamadı")
	return PermissionError("Alan öneriye kapalı")


def _preview_cell_reference(doc, reply: dict, expected_version: str) -> dict:
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	record_id = reply["record"]
	if not isinstance(record_id, str) or not record_id.strip() or len(record_id) > 140:
		raise ValueError("Geçersiz kayıt")
	try:
		cell = _cell_address(doc, reply["table"], reply["row"], reply["field"])
		target_doctype, candidates, row = fields.reference_suggestion_service().accessible_cell_candidates(
			doc, cell
		)
	except ToolDenied as denial:
		raise _cell_denial(denial) from denial
	if not target_doctype or record_id not in {candidate.record_id for candidate in candidates}:
		raise PermissionError("İlişkili kayıt erişilebilir değil")
	return {
		"type": "cell-reference-preview",
		"table": cell.table,
		"row": cell.row,
		"idx": fields.row_position(row),
		"field": cell.field,
		"target": target_doctype,
		"record": record_id,
		"version": expected_version,
	}


def suggest_cell_reference(doc, table: str, row: str, fieldname: str, *, selector=None) -> dict:
	"""Suggest a record for one child table cell. The row is fixed by its `name`, never by position.

	The answer is matched with the current row after the model call. A deleted row raises
	`LookupError`, so the suggestion can never land on another row. Nothing is saved.
	"""
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	try:
		cell = _cell_address(doc, table, row, fieldname)
	except ToolDenied as denial:
		raise _cell_denial(denial) from denial
	service = fields.reference_suggestion_service(selector)
	version = str(getattr(doc, "modified", "") or "")
	reply = {
		"type": "cell-reference-suggestion",
		"table": cell.table,
		"row": cell.row,
		"field": cell.field,
		"approval_required": True,
		"version": version,
	}
	try:
		suggestion = service.suggest_cell(doc, cell) if service.selector is not None else None
		if suggestion is not None and _is_suggestable_cell(doc, table, fieldname):
			return {
				**reply,
				"idx": suggestion.idx,
				"target": suggestion.target_doctype,
				"record": suggestion.record_id,
				"candidates": list(suggestion.candidates),
			}
		if not _is_suggestable_cell(doc, table, fieldname):
			raise PermissionError("Alan öneriye kapalı")
		target_doctype, candidates, current_row = service.accessible_cell_candidates(doc, cell)
	except ToolDenied as denial:
		raise _cell_denial(denial) from denial
	return {
		**reply,
		"idx": fields.row_position(current_row),
		"target": target_doctype,
		"record": None,
		"candidates": [candidate.record_id for candidate in candidates],
	}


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
