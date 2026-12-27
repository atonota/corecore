"""G-138 field help on the site. The rules are in `help_content`; this module reads Frappe.

Contract: `contracts/platform_core-help.openapi.yaml`.
"""

from collections.abc import Iterable, Mapping
from typing import Protocol

import frappe
from frappe.model import NO_VALUE_FIELDS

from platform_core.shell.help_content import (
	COMPONENT,
	DEFAULT_RELEASE_NOTES,
	FIELD,
	HELP_URL_FIELDS,
	MAX_RELEASE_NOTES,
	PUBLISHED,
	ROUTE,
	coverage_report,
	resolve_component_help,
	resolve_field_help,
	resolve_release_notes,
	resolve_route_help,
)
from platform_core.shell.metadata import get_doctype

TOPIC = "PLT Help Topic"
TOPIC_ROLE = "PLT Help Topic Role"
TOPIC_FIELDS = [
	"name",
	"title",
	"content",
	"layer",
	"status",
	"target_type",
	"document_type",
	"fieldname",
	"component_id",
	"route_pattern",
	"app",
	"language",
	"version",
	"modified",
	*HELP_URL_FIELDS,
]
RELEASE_NOTE = "PLT Release Note"
RELEASE_NOTE_FIELDS = ["name", "version", "language", "content", "modified"]
MAX_NAME = 140
MAX_ROUTE = 500
# Site config key of the tenant's general support link (F8). Each tenant site sets its own value.
SUPPORT_URL_KEY = "shell_support_url"


def _invalid() -> None:
	frappe.throw(frappe._("A valid field is required.", context="shell.help"), frappe.ValidationError)


def _app_version(app: str) -> str | None:
	try:
		return str(frappe.get_attr(f"{app}.__version__"))
	except (AttributeError, ImportError):
		return None


def _support_url() -> str | None:
	"""The tenant's general support link from site config. The resolver drops blank or unsafe values."""
	return frappe.conf.get(SUPPORT_URL_KEY) or None


def _app_versions(topics: list[dict]) -> dict[str, str | None]:
	installed_apps = set(frappe.get_installed_apps())
	return {app: _app_version(app) for app in {topic.get("app") for topic in topics} if app in installed_apps}


def _published_topics(doctypes: list[str], fieldname: str | None = None) -> list[dict]:
	"""Read published field topics on the server. Users see them only through the field check."""
	filters = {"status": PUBLISHED, "target_type": FIELD, "document_type": ["in", doctypes]}
	if fieldname:
		filters["fieldname"] = fieldname
	return _topics_with_roles(filters)


def _topics_with_roles(filters: dict) -> list[dict]:
	"""System read of current-site topics; resolvers enforce publication, target and user roles.

	Help records are manager-editable. They are not directly readable by panel users.
	The field entry point additionally checks the shell's DocType and field permissions.
	"""
	# list-limit: the help topics of one field or component, a small settings table.
	topics = frappe.get_all(TOPIC, filters=filters, fields=TOPIC_FIELDS, order_by="modified desc")
	if not topics:
		return []
	roles: dict[str, list[str]] = {}
	# list-limit: the role rows of the topics read above, a few per topic.
	for row in frappe.get_all(
		TOPIC_ROLE,
		filters={"parenttype": TOPIC, "parent": ["in", [topic.name for topic in topics]]},
		fields=["parent", "role"],
	):
		roles.setdefault(row.parent, []).append(row.role)
	return [{**topic, "roles": roles.get(topic.name, [])} for topic in topics]


def get_field_help(doctype: str, fieldname: str, user: str, language: str | None = None) -> dict:
	"""Return the help of one field. The field must be visible to the user in the shell metadata."""
	for value in (doctype, fieldname):
		if not isinstance(value, str) or not value.strip() or len(value) > MAX_NAME:
			_invalid()
	if language is not None and (not isinstance(language, str) or len(language) > 20):
		_invalid()
	# The shell metadata applies the DocType permission, permission levels, masks and the site policy.
	# It raises PermissionError when the user cannot read the document type.
	schema = get_doctype(doctype, user)["schema"]
	fields = {field["fieldname"]: field for field in schema["fields"]}
	readable = fieldname in fields
	name = schema["name"]
	answer = resolve_field_help(
		doctype=name,
		fieldname=fieldname,
		readable=readable,
		topics=_published_topics([name], fieldname) if readable else [],
		description=fields[fieldname].get("description") if readable else None,
		language=language or frappe.local.lang or "en",
		version=_app_version(frappe.get_doctype_app(name)),
		roles=frappe.get_roles(user),
		support_url=_support_url(),
	)
	if answer["message"]:
		answer["message"] = frappe._(answer["message"], context="shell.help")
	return {"doctype": name, "fieldname": fieldname, **answer}


def get_component_help(component_id: str, user: str, language: str | None = None) -> dict | None:
	"""Read component help on the request's site, restricted to the current user's roles."""
	if not isinstance(component_id, str) or not component_id.strip() or len(component_id) > MAX_NAME:
		frappe.throw(frappe._("A valid component identifier is required."), frappe.ValidationError)
	if language is not None and (not isinstance(language, str) or len(language) > 20):
		_invalid()
	topics = _topics_with_roles({"status": PUBLISHED, "target_type": COMPONENT, "component_id": component_id})
	return resolve_component_help(
		component_id=component_id,
		topics=topics,
		language=language or frappe.local.lang or "en",
		versions=_app_versions(topics),
		roles=frappe.get_roles(user),
	)


def get_route_help(route: str, user: str, language: str | None = None) -> dict:
	"""Read the page help of one route on the request's site (F9), or the generic answer (F8)."""
	if (
		not isinstance(route, str)
		or not route.startswith("/")
		or len(route) > MAX_ROUTE
		or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in route)
	):
		frappe.throw(
			frappe._("A valid page route is required.", context="shell.help"), frappe.ValidationError
		)
	if language is not None and (not isinstance(language, str) or len(language) > 20):
		_invalid()
	# Route patterns use placeholders, so the match runs in Python over published route topics.
	topics = _topics_with_roles({"status": PUBLISHED, "target_type": ROUTE})
	answer = resolve_route_help(
		route=route,
		topics=topics,
		language=language or frappe.local.lang or "en",
		versions=_app_versions(topics),
		roles=frappe.get_roles(user),
		support_url=_support_url(),
	)
	if answer["message"]:
		answer["message"] = frappe._(answer["message"], context="shell.help")
	return answer


def get_help_coverage(app: str) -> dict:
	"""Share of value fields with help in the document types of one installed application."""
	frappe.only_for("System Manager")
	if not isinstance(app, str) or app not in frappe.get_installed_apps():
		frappe.throw(
			frappe._("Select an installed application.", context="shell.help"), frappe.ValidationError
		)
	# list-limit: the document types of one installed application, fixed by its code.
	doctypes = frappe.get_all(
		"DocType",
		filters={"module": ["in", frappe.get_module_list(app)], "istable": 0},
		pluck="name",
		order_by="name asc",
	)
	fields = [
		{
			"doctype": doctype,
			"fieldname": field.fieldname,
			"description": field.description,
			"is_custom": bool(field.get("is_custom_field")),
		}
		for doctype in doctypes
		for field in frappe.get_meta(doctype).fields
		if field.fieldtype not in NO_VALUE_FIELDS
	]
	topics = _published_topics(doctypes) if doctypes else []
	return {"app": app, **coverage_report(fields, topics)}


def _note_count(limit) -> int:
	"""The requested number of versions, a whole number from 1 to MAX_RELEASE_NOTES."""
	text = str(limit).strip() if isinstance(limit, (int, str)) and not isinstance(limit, bool) else ""
	if not text.isdigit() or not 1 <= int(text) <= MAX_RELEASE_NOTES:
		frappe.throw(
			frappe._("The note count must be a whole number from 1 to 50.", context="shell.help"),
			frappe.ValidationError,
		)
	return int(text)


class ReleaseNoteStore(Protocol):
	"""Persistence port for product release notes on the current site."""

	def list_notes(self) -> Iterable[Mapping]: ...


class FrappeReleaseNoteStore:
	"""Site database store for "PLT Release Note" rows."""

	def list_notes(self) -> list[dict]:
		# list-limit: one row per version and language, a small settings table edited by the platform.
		return frappe.get_all(RELEASE_NOTE, fields=RELEASE_NOTE_FIELDS, order_by="modified desc")


class ReleaseNoteService:
	"""Read the latest release notes in the reader's language. The store comes via constructor."""

	def __init__(self, store: ReleaseNoteStore) -> None:
		if store is None or not callable(getattr(store, "list_notes", None)):
			raise TypeError("ReleaseNoteService needs a store with a list_notes() method.")
		self._store = store

	def read(
		self,
		*,
		user: str,
		language: str | None = None,
		limit=None,
		default_language: str | None = None,
	) -> dict:
		if not isinstance(user, str) or not user.strip() or user == "Guest":
			raise frappe.PermissionError
		if language is not None and (not isinstance(language, str) or not language.strip() or len(language) > 20):
			frappe.throw(
				frappe._("A valid language code is required.", context="shell.help"),
				frappe.ValidationError,
			)
		count = DEFAULT_RELEASE_NOTES if limit in (None, "") else _note_count(limit)
		reader_language = (language or "").strip() or (default_language or "").strip() or "en"
		return {
			"language": reader_language,
			"notes": resolve_release_notes(
				notes=self._store.list_notes(),
				language=reader_language,
				limit=count,
			),
		}


def get_release_notes(user: str, language: str | None = None, limit=None) -> dict:
	"""Return the latest release notes in the reader's language (CC-P314).

	`user` is the signed-in session user; the notes are the same for every user of the site.
	Without a `language` the session language is used. A version without a note in that
	language shows its `en-GB` note.
	"""
	service = ReleaseNoteService(FrappeReleaseNoteStore())
	return service.read(
		user=user,
		language=language,
		limit=limit,
		default_language=getattr(frappe.local, "lang", None),
	)
