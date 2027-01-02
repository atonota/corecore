# SPDX-License-Identifier: MIT
"""CC-P778: named panel places where a module may add its own part, each with a version.

A module declares its parts in the `app_module_extensions` hook. Each part names a slot, the
slot version it was written for and its target record type. The manifest lists the valid parts.
A part with a conflicting id, a hidden field or an unknown target is refused with a reason.
The panel never decides access: the server filters by the user's roles on every request.
A record detail part is also left out when its field is above the user's read levels (CC-P748).
"""

import logging
from types import ModuleType

from platform_core.shell import app_modules
from platform_core.shell.app_modules import _deny, _handler, normalize_entry_id, qualified_permission

logger = logging.getLogger(__name__)

EXTENSIONS_HOOK = "app_module_extensions"
# Each slot has one supported version. A part written for another version is refused.
EXTENSION_SLOTS = {"record_detail": 1, "list_selection": 1, "action_menu": 1}


def slot_catalog() -> list[dict]:
	"""Return the named slots and their versions, sorted by id."""
	return [{"id": slot, "version": version} for slot, version in sorted(EXTENSION_SLOTS.items())]


class ExtensionDeclarationError(ValueError):
	"""A part declaration is refused. `reason` is the code the manifest shows."""

	def __init__(self, reason: str) -> None:
		super().__init__(reason)
		self.reason = reason


def _entry_id(declaration) -> str:
	if not isinstance(declaration, dict):
		return ""
	entry_id = declaration.get("id")
	return normalize_entry_id(entry_id) if isinstance(entry_id, str) else ""


class ExtensionCatalog:
	"""Build the slot parts of one app for the session user.

	`site` is the Frappe module of the caller, so the manifest and this catalogue read one site.
	"""

	def __init__(self, site: ModuleType) -> None:
		self._site = site

	def read(self, app: str) -> tuple[list[dict], list[dict[str, str]]]:
		"""Return the visible parts and the refused declarations with their reasons."""
		declarations = list(self._site.get_hooks(EXTENSIONS_HOOK, app_name=app) or [])
		ids = [_entry_id(declaration) for declaration in declarations]
		extensions: list[dict] = []
		rejected: list[dict[str, str]] = []
		roles: set[str] | None = None
		for entry_id, declaration in zip(ids, declarations, strict=True):
			try:
				if not entry_id:
					raise ExtensionDeclarationError("invalid_id")
				# A conflicting id refuses every declaration that shares it. No declaration wins.
				if ids.count(entry_id) > 1:
					raise ExtensionDeclarationError("duplicate_id")
				extension = self._validated(app, entry_id, declaration)
			except ExtensionDeclarationError as error:
				logger.warning("Extension %r of app %r is refused: %s", entry_id, app, error.reason)
				rejected.append({"id": entry_id, "reason": error.reason})
				continue
			if extension["permission"] is not None:
				if roles is None:
					roles = set(self._site.get_roles(self._site.session.user))
				if extension["permission"] not in roles:
					continue
			if not self._site.has_permission(extension["doctype"], "read"):
				continue
			field = extension["field"]
			if field is not None and not self._field_readable(extension["doctype"], field):
				continue
			extensions.append(extension)
		return extensions, rejected

	def _field_readable(self, doctype: str, fieldname: str) -> bool:
		"""CC-P748: a field above the session user's read levels is hidden from that user.

		Level 0 is covered by the record type's read check. Frappe's Meta.get_permlevel_access gives the
		levels the user's roles may read.
		"""
		user = self._site.session.user
		meta = self._site.get_meta(doctype)
		permlevel = int(meta.get_field(fieldname).permlevel or 0)
		if permlevel == 0 or user == "Administrator":
			return True
		return permlevel in meta.get_permlevel_access(permission_type="read", user=user)

	def _validated(self, app: str, entry_id: str, declaration: dict) -> dict:
		title = declaration.get("title")
		if not isinstance(title, str) or not title.strip():
			raise ExtensionDeclarationError("invalid_title")
		slot = declaration.get("slot")
		if slot not in EXTENSION_SLOTS:
			raise ExtensionDeclarationError("unknown_slot")
		version = declaration.get("slot_version")
		if isinstance(version, bool) or version != EXTENSION_SLOTS[slot]:
			raise ExtensionDeclarationError("unsupported_slot_version")
		permission = None
		if declaration.get("permission") is not None:
			permission = qualified_permission(app, declaration["permission"])
			if permission is None:
				raise ExtensionDeclarationError("invalid_permission")
		doctype = declaration.get("doctype")
		field = declaration.get("field")
		action = declaration.get("action")
		self._check_target(app, slot, doctype, field, action)
		return {
			"id": entry_id,
			"title": title,
			"slot": slot,
			"slot_version": version,
			"doctype": doctype,
			"field": field,
			"action": action,
			"permission": permission,
		}

	def _check_target(self, app: str, slot: str, doctype, field, action) -> None:
		if not isinstance(doctype, str) or not doctype:
			raise ExtensionDeclarationError("unknown_target")
		try:
			meta = self._site.get_meta(doctype)
		except self._site.DoesNotExistError:
			raise ExtensionDeclarationError("unknown_target") from None
		if field is not None:
			if slot != "record_detail" or not isinstance(field, str):
				raise ExtensionDeclarationError("unknown_target")
			docfield = meta.get_field(field)
			if docfield is None:
				raise ExtensionDeclarationError("unknown_target")
			if docfield.hidden:
				raise ExtensionDeclarationError("hidden_field")
		if slot == "action_menu":
			if not isinstance(action, str) or _handler(app, action) is None:
				raise ExtensionDeclarationError("unknown_target")
		elif action is not None:
			raise ExtensionDeclarationError("unknown_target")


def add_slot_parts(manifest: dict) -> dict:
	"""Add the slot catalogue and each listed app's slot parts to a built v1 manifest.

	An app entry gets `extensions` only when the app declares parts, so an old entry keeps its v1 fields.
	"""
	catalog = ExtensionCatalog(app_modules.frappe)
	for entry in manifest["apps"]:
		extensions, rejected = catalog.read(entry["name"])
		if extensions or rejected:
			entry["extensions"] = extensions
		if rejected:
			entry["rejected_extensions"] = rejected
	manifest["extension_slots"] = slot_catalog()
	return manifest


def action_part(app, part_id, record) -> dict:
	"""Return the action menu part for one record, checked again for the session user (CC-P779).

	The part comes from the module's hooks, never from the request. The user needs the part's role and
	read access to its record type. The record must exist on the current site and be writable for the user.
	"""
	site = app_modules.frappe
	if not all(isinstance(given, str) and given for given in (app, part_id, record)):
		_deny()
	# An app that this site does not install has no parts here, even when its code is importable.
	if app not in site.get_installed_apps():
		_deny()
	entry_id = normalize_entry_id(part_id)
	extensions, _rejected = ExtensionCatalog(site).read(app)
	matches = (part for part in extensions if part["id"] == entry_id and part["slot"] == "action_menu")
	part = next(matches, None)
	if part is None or not site.db.exists(part["doctype"], record):
		_deny()
	if not site.has_permission(part["doctype"], "write", doc=record):
		_deny()
	return part
