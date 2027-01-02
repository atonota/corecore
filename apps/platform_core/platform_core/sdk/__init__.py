# SPDX-License-Identifier: MIT
"""Site-specific module and field contracts for Frappe applications."""

import asyncio
import inspect
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from platform_core.sdk.grapheme import GraphemeSegmenter, grapheme_length, grapheme_truncate
from platform_core.sdk.organization_party import (
	OrganizationParty,
	OrganizationProviderUnavailableError,
	get_organization,
	map_organization,
	organization_party,
	record_organization,
)
from platform_core.sdk.party_duplicates import (
	DuplicateCandidate,
	MergePreview,
	find_possible_duplicates,
	merge_parties,
	preview_party_merge,
)
from platform_core.sdk.party_reference import (
	PartyRecordReference,
	link_party_reference,
	parties_for_reference,
	party_references,
)
from platform_core.sdk.party_role import (
	CustomerRole,
	PortalAccess,
	SupplierRole,
	invite_to_portal,
	mark_as_customer,
	mark_as_supplier,
	remove_customer_role,
)
from platform_core.sdk.person_affiliation import (
	PersonAffiliation,
	person_affiliations,
	record_affiliation,
)
from platform_core.sdk.person_name import PersonName as PersonName

# CC-P406: the SDK carries its own version, separate from the platform_core package version.
# A module states the SDK range it supports in `[tool.platform_core] sdk` of its `pyproject.toml`.
# Raise the major number when a module written for the old SDK can break.
SDK_VERSION = "1.0.0"

# CC-P418: message sources are en-GB. Turkish and other languages live in `translations/*.csv`
# under this context. `dev/ai_readiness/sdk_source_language.py` rejects Turkish message sources.
TRANSLATION_CONTEXT = "platform_core.sdk"


def sdk_message(source: str) -> str:
	"""Translate an SDK message into the language of the current site user.

	Outside a Frappe site, for example in plain unit tests, the en-GB source comes back unchanged.
	"""
	try:
		import frappe
	except ImportError:
		return source
	if not getattr(getattr(frappe, "local", None), "site", None):
		return source
	try:
		return frappe._(source, context=TRANSLATION_CONTEXT)
	except Exception:
		# A broken translation cache must not hide the SDK error itself. Show the en-GB source.
		return source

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
_CORE_APPS = frozenset({"frappe", "platform_core"})
_CLOSED_MODULES_KEY = "closed_app_modules"
_ENABLED_APPS_KEY = "sdk_enabled_apps"
_SUBSCRIPTIONS_KEY = "platform_subscriptions"


def _site_config(frappe_module) -> Mapping[str, object]:
	site_conf = getattr(frappe_module, "conf", None)
	if not hasattr(site_conf, "get"):
		site_conf = getattr(getattr(frappe_module, "local", None), "conf", None)
	return site_conf if hasattr(site_conf, "get") else {}


def _installed_apps(frappe_module) -> set[str]:
	reader = frappe_module.get_installed_apps
	try:
		parameters = inspect.signature(reader).parameters.values()
	except (TypeError, ValueError):
		parameters = ()
	accepts_bench_flag = any(
		param.kind is inspect.Parameter.VAR_KEYWORD or param.name == "_ensure_on_bench"
		for param in parameters
	)
	installed = reader(_ensure_on_bench=True) if accepts_bench_flag else reader()
	return {app for app in (installed or ()) if isinstance(app, str)}


def _open_sdk_apps(site_conf: Mapping[str, object], installed: set[str]) -> set[str]:
	configured_enabled = site_conf.get(_ENABLED_APPS_KEY)
	if not isinstance(configured_enabled, list):
		return set()
	enabled = {app for app in configured_enabled if isinstance(app, str)} - _CORE_APPS
	configured_closed = site_conf.get(_CLOSED_MODULES_KEY)
	if isinstance(configured_closed, list):
		enabled -= {app for app in configured_closed if isinstance(app, str)} - _CORE_APPS
	candidates = installed & enabled
	managed = site_conf.get(_SUBSCRIPTIONS_KEY)
	if candidates and isinstance(managed, Mapping) and any(app in managed for app in candidates):
		from platform_core import subscription

		enabled = {app for app in candidates if subscription.module_endpoints_open(app)}
	return enabled


class Registry:
	"""Build a per-request registry from installed applications only."""

	def __init__(self, installed: set[str], enabled: set[str], loader: Callable[[str], type] | None = None):
		self._allowed = (installed & enabled) - _CORE_APPS
		self._entries: dict[str, Extension] = {}
		self._loader = loader

	def register(self, entry: Extension) -> None:
		if entry.app not in self._allowed:
			raise PermissionError(entry.app)
		if not isinstance(entry.version, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", entry.version):
			raise ValueError(sdk_message("A module version is required."))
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

	def apps(self) -> tuple[str, ...]:
		"""Technical names of the applications that are both installed and enabled on this site."""
		return tuple(sorted(self._allowed))

	def catalog(self) -> tuple[Extension, ...]:
		return tuple(self._entries[k] for k in sorted(self._entries))

	@classmethod
	def current(cls):
		import frappe

		installed = _installed_apps(frappe)
		enabled = _open_sdk_apps(_site_config(frappe), installed)
		registry = cls(
			installed,
			enabled,
			lambda path: frappe.get_attr(path),
		)
		for app in sorted(registry._allowed):
			for module_hook in frappe.get_hooks("sdk_modules", app_name=app) or []:
				if not isinstance(module_hook, dict) or not isinstance(module_hook.get("actions"), (list, tuple)):
					raise ValueError(sdk_message("Invalid module definition."))
				registry.register(Extension(app, module_hook["name"], tuple(module_hook["actions"]),
					module_hook.get("version", ""), module_hook.get("module_class", "")))
		return registry


TEXT_SUGGEST_TYPES = frozenset({"Data", "Small Text", "Text"})
REFERENCE_SUGGEST_TYPES = frozenset({"Link", "Dynamic Link"})
SUGGEST_FIELD_TYPES = TEXT_SUGGEST_TYPES | REFERENCE_SUGGEST_TYPES
EXTRACTION_SUGGEST_TYPES = TEXT_SUGGEST_TYPES | frozenset(
	{"Long Text", "Int", "Long Int", "Float", "Currency", "Percent", "Check", "Select", "Date"}
)


@dataclass(frozen=True, slots=True)
class FieldPolicy:
	readable: frozenset[str]
	writable: frozenset[str]
	allowed: frozenset[str]

	def describe(self, field, sensitive: bool, choices: tuple[dict[str, str], ...] = ()) -> dict | None:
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
		fieldtype = getattr(field, "fieldtype", None)
		if fieldtype == "Select":
			suggest = editable and name in self.allowed and bool(choices)
			return {
				"field": name,
				"editable": bool(editable),
				"mode": "suggest" if suggest else "manual",
				"choices": [dict(choice) for choice in choices],
			}
		suggest = editable and name in self.allowed and fieldtype in SUGGEST_FIELD_TYPES
		return {"field": name, "editable": bool(editable), "mode": "suggest" if suggest else "manual"}


def _ai_fields(kind: str) -> frozenset[str]:
	"""Fields the site opened to AI suggestions with `sdk_ai_fields`."""
	import frappe

	site_conf = getattr(frappe, "conf", None)
	config = (site_conf.get("sdk_ai_fields") if hasattr(site_conf, "get") else None) or {}
	allowed = config.get(kind, []) if isinstance(config, dict) else []
	if not isinstance(allowed, (list, tuple, set, frozenset)):
		return frozenset()
	return frozenset(name for name in allowed if isinstance(name, str))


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
		from platform_core.identity.api import may_process_personal_data

		readable_names = set(self.field_rules.readable(meta))
		allowed_ai_fields = _ai_fields(kind) if may_process_personal_data(session_user) else frozenset()
		rules = FieldPolicy(frozenset(readable_names), frozenset(writable_names), allowed_ai_fields)
		option_factory = getattr(self.field_rules, "select_option_service", None)
		option_service = option_factory() if callable(option_factory) else None
		nodes = []
		for field in getattr(meta, "fields", ()):
			is_sensitive = (
				bool(getattr(field, "mask", False))
				or self.policy_rules.is_secret_field(field)
				or self.field_rules.is_personal(field)
			)
			choices = ()
			if getattr(field, "fieldtype", None) == "Select" and option_service is not None:
				choices = tuple(opt.as_choice() for opt in option_service.current_options(kind, field))
			node = rules.describe(field, is_sensitive, choices)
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


def _check_text_field(doc, fieldname: str) -> None:
	if not _is_suggestable_field(doc, fieldname, TEXT_SUGGEST_TYPES):
		raise PermissionError(sdk_message("The field is closed to suggestions."))


def preview(doc, reply: dict, expected_version: str) -> dict:
	"""Preview the output. The existing suggestion flow handles approval and persistence."""
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	if not expected_version or str(doc.modified) != expected_version:
		raise ValueError(sdk_message("The record has changed."))
	if not isinstance(reply, dict):
		raise ValueError(sdk_message("Invalid suggestion."))
	keys = set(reply)
	if keys == {"field", "option"}:
		for node in schema(doc):
			if node["field"] == reply["field"] and "choices" in node and node["mode"] == "suggest":
				meta = fields.get_meta(doc.doctype)
				target_field = meta.get_field(node["field"])
				matched = fields.select_option_service().match(doc.doctype, target_field, reply["option"])
				return {
					"type": "option-preview",
					"field": node["field"],
					"option": matched.code,
					"label": matched.label,
					"choices": [dict(choice) for choice in node["choices"]],
					"version": expected_version,
				}
		raise PermissionError(sdk_message("Field is closed to option suggestions"))
	if keys == {"field", "text"}:
		text = reply["text"]
		if (
			not isinstance(text, str)
			or not text.strip()
			or len(text) > 32_768
			or grapheme_length(text) > 4096
		):
			raise ValueError(sdk_message("Invalid text."))
		fieldname = reply["field"]
		_check_text_field(doc, fieldname)
		return {
			"type": "text-preview",
			"field": fieldname,
			"text": text,
			"version": expected_version,
		}
	if keys == {"field", "record"}:
		record_id = reply["record"]
		if not isinstance(record_id, str) or not record_id.strip() or len(record_id) > 140:
			raise ValueError(sdk_message("Invalid record."))
		fieldname = reply["field"]
		if not _is_suggestable_field(doc, fieldname, REFERENCE_SUGGEST_TYPES):
			raise PermissionError(sdk_message("The field is closed to suggestions."))
		try:
			target_doctype, candidates = fields.reference_suggestion_service().accessible_candidates(
				doc, fieldname
			)
		except ToolDenied as denial:
			raise PermissionError(sdk_message("The field is closed to suggestions.")) from denial
		allowed_ids = {candidate.record_id for candidate in candidates}
		if not target_doctype or record_id not in allowed_ids:
			raise PermissionError(sdk_message("The linked record is not accessible."))
		return {
			"type": "reference-preview",
			"field": fieldname,
			"target": target_doctype,
			"record": record_id,
			"version": expected_version,
		}
	if keys == {"table", "row", "field", "record"}:
		return _preview_cell_reference(doc, reply, expected_version)
	raise ValueError(sdk_message("Invalid suggestion."))


class FieldSuggestions:
	"""Keep one instance per editing session and server document on the same event loop."""

	def __init__(self, doc, provider: Callable[[str, str], Awaitable[str]] | None):
		self._doc = doc
		self._provider = provider
		self._latest: dict[str, asyncio.Task] = {}

	def submit(self, fieldname: str, text: str) -> asyncio.Task[dict | None]:
		"""Submit every edit, including clears. Only display non-None previews."""
		task = asyncio.create_task(self._suggest(fieldname, text, str(self._doc.modified)))
		self._latest[fieldname] = task
		return task

	async def _suggest(self, fieldname: str, text: str, version: str) -> dict | None:
		request = asyncio.current_task()
		try:
			if not text.strip() or self._provider is None:
				return None
			await asyncio.sleep(0.3)
			if self._latest.get(fieldname) is not request or str(self._doc.modified) != version:
				return None
			_check_text_field(self._doc, fieldname)
			try:
				suggestion = await self._provider(fieldname, text)
			except TimeoutError:
				return None
			if self._latest.get(fieldname) is not request:
				return None
			return preview(self._doc, {"field": fieldname, "text": suggestion}, version)
		finally:
			if self._latest.get(fieldname) is request:
				del self._latest[fieldname]


def _cell_address(doc, table: str, row: str, fieldname: str):
	"""Check the site allow list for a child cell and fix it by table, row identity and field."""
	from platform_core.ai import fields

	if not all(isinstance(part, str) and part.strip() and len(part) <= 140 for part in (table, row, fieldname)):
		raise ValueError(sdk_message("Invalid cell."))
	if not _is_suggestable_cell(doc, table, fieldname):
		raise PermissionError(sdk_message("The field is closed to suggestions."))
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
		return LookupError(sdk_message("The target row was not found."))
	return PermissionError(sdk_message("The field is closed to suggestions."))


def _preview_cell_reference(doc, reply: dict, expected_version: str) -> dict:
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	record_id = reply["record"]
	if not isinstance(record_id, str) or not record_id.strip() or len(record_id) > 140:
		raise ValueError(sdk_message("Invalid record."))
	try:
		cell = _cell_address(doc, reply["table"], reply["row"], reply["field"])
		target_doctype, candidates, row = fields.reference_suggestion_service().accessible_cell_candidates(
			doc, cell
		)
	except ToolDenied as denial:
		raise _cell_denial(denial) from denial
	if not target_doctype or record_id not in {candidate.record_id for candidate in candidates}:
		raise PermissionError(sdk_message("The linked record is not accessible."))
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
			raise PermissionError(sdk_message("The field is closed to suggestions."))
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
		raise PermissionError(sdk_message("The field is closed to suggestions."))
	service = fields.reference_suggestion_service(selector)
	version = str(getattr(doc, "modified", "") or "")
	if service.selector is not None:
		try:
			suggestion = service.suggest(doc, fieldname)
		except ToolDenied as denial:
			raise PermissionError(sdk_message("The field is closed to suggestions.")) from denial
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
		raise PermissionError(sdk_message("The field is closed to suggestions."))
	try:
		target_doctype, candidates = service.accessible_candidates(doc, fieldname)
	except ToolDenied as denial:
		raise PermissionError(sdk_message("The field is closed to suggestions.")) from denial
	return {
		"type": "reference-suggestion",
		"field": fieldname,
		"target": target_doctype,
		"record": None,
		"candidates": [candidate.record_id for candidate in candidates],
		"approval_required": True,
		"version": version,
	}


def suggest_option(doc, fieldname: str, expected_version: str, *, hint: str = "", service=None) -> dict:
	"""Suggest one Select option code from the field's current defined list without mutating doc."""
	from platform_core.ai import fields

	active_service = fields.select_option_service() if service is None else service
	return active_service.suggest(doc, fieldname, expected_version, hint=hint)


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
		raise PermissionError(sdk_message("The field is closed to suggestions."))
	field = fields.get_meta(doc.doctype).get_field(fieldname)
	completer = completer if completer is not None else fields.site_completer()
	if field is None or completer is None:
		return empty
	suggestion = fields.TextCompletionService(completer).suggest(field, text, cursor)
	# Check access again after the model call. Permissions may change while it runs.
	if suggestion is None or not _suggestable(doc, fieldname):
		return empty
	return dict(empty, suggestions=[suggestion])


def site_file_extractor():
	"""The site's extractor, or None when the site chose none or chose one no app permits.

	An installed app permits an extractor by listing its path in the `ai_file_extractors` hook.
	The site picks one of them with `ai_file_extractor` in its configuration.
	"""
	import frappe

	path = (getattr(frappe, "conf", None) or {}).get("ai_file_extractor")
	if not isinstance(path, str) or not path.strip():
		return None
	if path not in (frappe.get_hooks("ai_file_extractors") or []):
		return None
	extractor = frappe.get_attr(path)
	return extractor if callable(extractor) else None


def _file_suggestable(doc, fieldname: str) -> bool:
	from platform_core.ai import fields

	if fieldname not in _ai_fields(doc.doctype):
		return False
	field = fields.get_meta(doc.doctype).get_field(fieldname)
	if field is None or field.fieldtype not in fields.FILE_SUGGESTION_TYPES:
		return False
	return any(node["field"] == fieldname and node["editable"] for node in schema(doc))


def suggest_from_file(
	doc,
	fieldname: str,
	file_name: str,
	extractor=None,
	*,
	expected_language: str | None = None,
	writing_direction: str | None = None,
) -> dict:
	"""Suggest one field value from a file the user may read. The record is not changed.

	The field must be editable and open to AI suggestions. The user must be able to read the
	file. Otherwise the file is not read and the extractor does not run. The answer names the
	source page. The user approves it, and the existing suggestion flow saves it.
	"""
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	empty = {"type": "file-suggestion", "field": fieldname, "suggestions": []}
	if not isinstance(fieldname, str) or not _file_suggestable(doc, fieldname):
		raise PermissionError(sdk_message("Field is closed to suggestions"))
	try:
		attachment = fields.readable_attachment(file_name)
	except ToolDenied:
		raise PermissionError(sdk_message("File is not readable")) from None
	extractor = extractor if extractor is not None else site_file_extractor()
	if extractor is None:
		return empty
	field = fields.get_meta(doc.doctype).get_field(fieldname)
	suggestion = fields.FileValueExtractionService(extractor).suggest(
		field, attachment, expected_language=expected_language, writing_direction=writing_direction
	)
	# Check access again after extraction. Permissions and shares may change while it runs.
	if (
		suggestion is None
		or not _file_suggestable(doc, fieldname)
		or not fields.attachment_readable(file_name)
	):
		return empty
	file_suggestion = {
		"value": suggestion.suggested,
		"source": {"file": attachment.name, "page": suggestion.page},
	}
	if suggestion.seal_detected is not None:
		file_suggestion["seal_detected"] = suggestion.seal_detected
	return dict(empty, suggestions=[file_suggestion])


def _configured_ai_fields(doctype: str) -> frozenset[str]:
	import frappe

	config = frappe.conf.get("sdk_ai_fields") or {}
	allowed = config.get(doctype, []) if isinstance(config, dict) else []
	if not isinstance(allowed, list):
		return frozenset()
	return frozenset(entry for entry in allowed if isinstance(entry, str))


def _is_extractable_field(doc, fieldname: str) -> bool:
	if not isinstance(fieldname, str) or fieldname not in _configured_ai_fields(doc.doctype):
		return False
	if not any(node["editable"] and node["field"] == fieldname for node in schema(doc)):
		return False
	field = _meta_field(doc, fieldname)
	return field is not None and getattr(field, "fieldtype", None) in EXTRACTION_SUGGEST_TYPES


def extract_field(doc, fieldname: str, source_text: str, *, extractor=None) -> dict:
	"""Extract a field candidate and separate low-confidence or unverified outputs for review."""
	from platform_core.ai import fields
	from platform_core.ai.errors import ToolDenied

	if not _is_extractable_field(doc, fieldname):
		raise PermissionError(sdk_message("The field is closed to suggestions."))
	service = (
		fields.field_extraction_service()
		if extractor is None
		else fields.field_extraction_service(extractor)
	)
	try:
		outcome = service.extract(doc, fieldname, source_text)
	except ToolDenied as denial:
		if denial.code in ("invalid_arguments", "unexpected_tool_call", "protocol_error"):
			raise ValueError(str(denial)) from denial
		raise PermissionError(sdk_message("The field is closed to suggestions.")) from denial
	if not _is_extractable_field(doc, fieldname):
		raise PermissionError(sdk_message("The field is closed to suggestions."))
	return outcome.to_dict()


from platform_core.sdk.name_match import (  # noqa: E402,F401
	IcaoNameMatchKey,
	MissingTransliterationProviderError,
	NameMatchError,
	NameMatchKey,
	NamePhoneticIndex,
	NameVariationDictionary,
	ScriptTransliterationProvider,
	SiteNameVariationDictionary,
	SiteScriptTransliterationProvider,
	StaticNameVariationDictionary,
	UnsupportedScriptError,
	icao_mrz,
	name_match_key,
	site_name_match_key,
)
from platform_core.sdk.work_calendar import add_business_days, is_business_day  # noqa: E402,F401
from platform_core.sdk.domain_glossary import (  # noqa: E402,F401
	ConflictingDomainTermError,
	DomainGlossary,
	DomainGlossaryError,
	DomainGlossaryModule,
	DomainProfileInspector,
	DomainTerm,
	IncompatibleGlossaryAppError,
	UndefinedDomainTermError,
	default_domain_glossary,
)
