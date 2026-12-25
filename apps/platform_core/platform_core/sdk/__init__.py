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
		suggest = editable and name in self.allowed and field.fieldtype in {"Data", "Small Text", "Text"}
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


def preview(doc, reply: dict, expected_version: str) -> dict:
	"""Preview the output. The existing suggestion flow handles approval and persistence."""
	if not expected_version or str(doc.modified) != expected_version:
		raise ValueError("Kayıt değişti")
	if not isinstance(reply, dict) or set(reply) != {"field", "text"}:
		raise ValueError("Geçersiz öneri")
	text = reply["text"]
	if not isinstance(text, str) or not text.strip() or len(text) > 4096:
		raise ValueError("Geçersiz metin")
	for node in schema(doc):
		if node["mode"] == "suggest" and node["field"] == reply["field"]:
			return {"type": "text-preview", "field": node["field"], "text": text, "version": expected_version}
	raise PermissionError("Alan öneriye kapalı")


def _suggestable(doc, fieldname) -> bool:
	return any(node["field"] == fieldname and node["mode"] == "suggest" for node in schema(doc))


def complete(doc, fieldname: str, text: str, cursor: int, completer=None) -> dict:
	"""Suggest one completion at the cursor. The record is not changed here.

	Only a field in suggest mode sends text to the model. The answer is a preview. The user
	approves it, and the existing suggestion flow saves it.
	"""
	from platform_core.ai import fields

	empty = {"type": "text-completion", "field": fieldname, "suggestions": []}
	if not isinstance(fieldname, str) or not _suggestable(doc, fieldname):
		raise PermissionError("Alan öneriye kapalı")
	field = fields.get_meta(doc.doctype).get_field(fieldname)
	completer = completer if completer is not None else fields.site_completer()
	if field is None or completer is None:
		return empty
	suggestion = fields.TextCompletionService(completer).suggest(field, text, cursor)
	# Check access again after the model call. Permissions may change while it runs.
	if suggestion is None or not _suggestable(doc, fieldname):
		return empty
	return dict(empty, suggestions=[suggestion])
