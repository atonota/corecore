# SPDX-License-Identifier: MIT
"""Frappe uygulamaları için siteye özel modül ve alan sözleşmeleri."""

import re
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True, slots=True)
class Extension:
	app: str
	name: str
	actions: tuple[str, ...]
	version: str


class Registry:
	"""Her istek için yeni örnek. Kurulu uygulamalar dışından kod yüklemez."""

	def __init__(self, installed: set[str], enabled: set[str]):
		self._allowed = installed & enabled
		self._entries: dict[str, Extension] = {}

	def register(self, entry: Extension) -> None:
		if entry.app not in self._allowed:
			raise PermissionError(entry.app)
		if not isinstance(entry.version, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", entry.version):
			raise ValueError("Modül sürümü gerekli")
		if not all(re.fullmatch("[a-z][a-z0-9_]*", key) for key in (entry.app, entry.name, *entry.actions)):
			raise ValueError(entry.name)
		key = f"{entry.app}.{entry.name}"
		if key in self._entries or not entry.actions or len(entry.actions) != len(set(entry.actions)):
			raise ValueError(key)
		self._entries[key] = entry

	def resolve(self, key: str, action: str, permitted: Callable[[str, str], bool]) -> Extension:
		entry = self._entries.get(key)
		if not entry or action not in entry.actions or not permitted(key, action):
			raise PermissionError(key)
		return entry

	def catalog(self) -> tuple[Extension, ...]:
		return tuple(self._entries[k] for k in sorted(self._entries))

	@classmethod
	def current(cls):
		import frappe

		enabled = frappe.conf.get("sdk_enabled_apps")
		registry = cls(set(frappe.get_installed_apps()), set(enabled) if isinstance(enabled, list) else set())
		for app in sorted(registry._allowed):
			for module_hook in frappe.get_hooks("sdk_modules", app_name=app) or []:
				if not isinstance(module_hook, dict) or not isinstance(module_hook.get("actions"), (list, tuple)):
					raise ValueError("Geçersiz modül tanımı")
				registry.register(Extension(app, module_hook["name"], tuple(module_hook["actions"]), module_hook.get("version", "")))
		return registry


@dataclass(frozen=True, slots=True)
class FieldPolicy:
	readable: frozenset[str]
	writable: frozenset[str]
	allowed: frozenset[str]

	def describe(self, field, sensitive: bool) -> dict | None:
		"""Yalnız izinli alanların arayüz şeması. Kayıt değerlerini taşımaz."""
		name = field.fieldname
		if not name or name not in self.readable or field.hidden or sensitive:
			return None
		editable = name in self.writable and not field.read_only
		suggest = editable and name in self.allowed and field.fieldtype in {"Data", "Small Text", "Text"}
		return {"field": name, "editable": bool(editable), "mode": "suggest" if suggest else "manual"}


def schema(doc) -> list[dict]:
	"""Güvenilir sunucu belgesinden üret. İstemcinin gönderdiği izinleri kullanma."""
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
	"""Model çıktısını yalnızca önizle. Onay ve kayıt mevcut öneri akışına aittir."""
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
