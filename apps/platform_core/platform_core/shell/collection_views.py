# SPDX-License-Identifier: MIT
"""CC-P411: a module declares the Kanban, Gantt and pivot views of its own DocType.

A module app declares its views in its `hooks.py`. Each entry names one DocType, one view and
the fields the view uses:

	collection_views = [
		{"doctype": "Demo Task", "view": "kanban", "fields": {"status": "status"}},
		{"doctype": "Demo Task", "view": "gantt", "fields": {"start": "starts_on", "end": "ends_on"}},
		{"doctype": "Demo Task", "view": "pivot", "fields": {"rows": "status", "value": "hours"}},
	]

The table view is always open. A declared view opens only when every field exists, has a fitting
type and is readable by the user. Otherwise the view stays closed and the response gives the reason.
A closed view never names its fields, so a field the user cannot read never enters the response.
Contract: `contracts/platform_core-collection.openapi.yaml`, `list_views`.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

import frappe

HOOK = "collection_views"
TABLE_VIEW = "table"

STATUS_FIELDTYPES = frozenset({"Select", "Link"})
DATE_FIELDTYPES = frozenset({"Date", "Datetime"})
GROUP_FIELDTYPES = frozenset({"Select", "Link", "Data", "Date", "Datetime", "Check", "Int"})
NUMBER_FIELDTYPES = frozenset({"Int", "Float", "Currency", "Percent"})

# Each view role names whether it is required and the field types it accepts.
VIEW_ROLES: dict[str, dict[str, tuple[bool, frozenset[str]]]] = {
	"kanban": {"status": (True, STATUS_FIELDTYPES)},
	"gantt": {"start": (True, DATE_FIELDTYPES), "end": (True, DATE_FIELDTYPES)},
	"pivot": {
		"rows": (True, GROUP_FIELDTYPES),
		"columns": (False, GROUP_FIELDTYPES),
		"value": (False, NUMBER_FIELDTYPES),
	},
}

UNKNOWN_VIEW = "unknown_view"
DUPLICATE_VIEW = "duplicate_view"
FOREIGN_DOCTYPE = "foreign_doctype"
UNSUPPORTED_DOCTYPE = "unsupported_doctype"
INVALID_FIELDS = "invalid_fields"
UNKNOWN_FIELD = "unknown_field"
INVALID_FIELD_TYPE = "invalid_field_type"
FIELD_NOT_READABLE = "field_not_readable"


class ClosedView(Exception):
	"""A declared view stays closed. `role` names the view slot, never the field."""

	def __init__(self, reason: str, role: str | None = None) -> None:
		super().__init__(reason)
		self.reason = reason
		self.role = role

	def as_entry(self, view: str) -> dict:
		entry = {"view": view, "reason": self.reason}
		if self.role:
			entry["role"] = self.role
		return entry


@dataclass(frozen=True)
class Declaration:
	app: str
	view: str
	fields: object


def _default_readable_check(meta, user: str, fieldname: str) -> None:
	"""Raise PermissionError when the user cannot read the field for display."""
	from platform_core.shell.collection import check_readable, invalid_list

	check_readable(meta, user, [fieldname], invalid_list)


def _open_apps() -> list[str]:
	"""Return installed apps in install order, without the modules the site closed."""
	from platform_core.shell import app_modules

	closed = app_modules.closed_modules()
	return [
		app
		for app in frappe.get_installed_apps(_ensure_on_bench=True)
		if app not in closed and app_modules._endpoints_open(app)
	]


def _doctype_app(meta) -> str | None:
	module = getattr(meta, "module", None)
	return frappe.db.get_value("Module Def", module, "app_name") if module else None


class CollectionViewCatalog:
	"""Return the views a user may open for one DocType, built from the open modules' declarations."""

	def __init__(
		self,
		*,
		open_apps: Callable[[], Iterable[str]] = _open_apps,
		doctype_app: Callable[[object], str | None] = _doctype_app,
		readable_check: Callable[[object, str, str], None] = _default_readable_check,
	) -> None:
		for name, dependency in (
			("open_apps", open_apps),
			("doctype_app", doctype_app),
			("readable_check", readable_check),
		):
			if not callable(dependency):
				raise TypeError(f"CollectionViewCatalog {name} must be callable.")
		self._open_apps = open_apps
		self._doctype_app = doctype_app
		self._readable_check = readable_check

	def read(self, doctype: object, user: str) -> dict:
		if not isinstance(doctype, str) or not doctype or len(doctype) > 140:
			frappe.throw(frappe._("The DocType is not valid."), frappe.ValidationError)
		if not frappe.db.exists("DocType", doctype):
			raise frappe.DoesNotExistError
		meta = frappe.get_meta(doctype)
		if meta.issingle or meta.is_virtual:
			frappe.throw(frappe._("The DocType has no list views."), frappe.ValidationError)
		frappe.has_permission(doctype, "read", user=user, throw=True)

		views = [{"view": TABLE_VIEW, "fields": {}}]
		closed = []
		seen: set[str] = set()
		owner = self._doctype_app(meta)
		for declaration in self._declarations(doctype):
			try:
				if declaration.view in seen:
					raise ClosedView(DUPLICATE_VIEW)
				seen.add(declaration.view)
				views.append(
					{"view": declaration.view, "fields": self._check(meta, user, owner, declaration)}
				)
			except ClosedView as refusal:
				closed.append(refusal.as_entry(declaration.view))
		return {"doctype": meta.name, "views": views, "closed_views": closed}

	def _declarations(self, doctype: str) -> Iterable[Declaration]:
		for app in self._open_apps():
			for entry in frappe.get_hooks(HOOK, app_name=app) or []:
				if not isinstance(entry, dict) or entry.get("doctype") != doctype:
					continue
				view = entry.get("view")
				if not isinstance(view, str) or not view:
					continue
				yield Declaration(app=app, view=view, fields=entry.get("fields"))

	def _check(self, meta, user: str, owner: str | None, declaration: Declaration) -> dict:
		roles = VIEW_ROLES.get(declaration.view)
		if roles is None:
			raise ClosedView(UNKNOWN_VIEW)
		if declaration.app != owner:
			raise ClosedView(FOREIGN_DOCTYPE)
		if meta.istable:
			raise ClosedView(UNSUPPORTED_DOCTYPE)
		fields = declaration.fields
		if not isinstance(fields, dict) or set(fields) - set(roles):
			raise ClosedView(INVALID_FIELDS)
		chosen = {}
		for role, (required, fieldtypes) in roles.items():
			fieldname = fields.get(role)
			if fieldname is None and not required:
				continue
			if not isinstance(fieldname, str) or not fieldname:
				raise ClosedView(INVALID_FIELDS, role)
			field = meta.get_field(fieldname)
			if field is None:
				raise ClosedView(UNKNOWN_FIELD, role)
			if field.fieldtype not in fieldtypes:
				raise ClosedView(INVALID_FIELD_TYPE, role)
			try:
				self._readable_check(meta, user, fieldname)
			except frappe.PermissionError:
				raise ClosedView(FIELD_NOT_READABLE, role) from None
			chosen[role] = fieldname
		return chosen


def read_views(doctype: object, user: str, catalog: CollectionViewCatalog | None = None) -> dict:
	return (catalog or CollectionViewCatalog()).read(doctype, user)
