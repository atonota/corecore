# SPDX-License-Identifier: MIT
"""Append-only audit history and server-side post-hoc modification guard (CC-204).

Each company runs on its own Frappe site and database. `AuditHistory` takes its collaborating
services (record store, site and session context, clock, identifier factory and declared audit
types reader) through its constructor:

- `append` is the only write path. It validates the active company site and signed-in member
  against the session binding (`platform_core.identity.session_policy`), refuses colliding record
  identifiers so an existing row is never overwritten, and inserts one new `Activity Log` entry.
- `refuse_update_request` and `guard_document_write` block post-hoc modification, rename, cancel
  and unauthorized deletion requests on the server across core and site-module audit types.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

AUDIT_LOG_DOCTYPE = "Activity Log"
ACTIVITY_DOCTYPE = "PLT Activity Event"
# Keep the existing audit subjects for Activity Log consumers.
ACTIVITY_MESSAGES = {
	"record.approved": ("Record approved", "Record {0} was approved."),
	"record.approval_step": ("Approval step completed", "Approval step {1} for record {0} was completed."),
	"record.link_created": ("Record link created", "Link {0} was created."),
	"record.link_revoked": ("Record link revoked", "Link {0} was revoked."),
	"record.access_requested": ("Record access requested", "Access request {0} was submitted."),
	# PARTY-14: only the party name is stored. Address field values never enter the history.
	"party.address_changed": ("Party address changed", "The address of {0} was changed."),
}
AUDIT_DOCTYPES_HOOK = "audit_history_doctypes"
TRANSLATION_CONTEXT = "platform_core.audit"
MAX_IDENTIFIER_LENGTH = 140
MAX_CONTENT_LENGTH = 4096
ALLOWED_STATUSES = frozenset({"Success", "Failed"})
MUTATION_EVENTS = frozenset({"before_rename", "before_cancel", "before_update_after_submit"})
CORE_AUDIT_DOCTYPES = frozenset(
	{
		ACTIVITY_DOCTYPE,
		"Activity Log",
		"Access Log",
		"Permission Log",
		"Version",
		"PLT Role Change",
		"PLT AI Action Log",
		"PLT Terms Acceptance",
		"PLT Support Session",
	}
)


class AuditHistoryTamperError(PermissionError):
	"""Raised when a caller attempts to modify, overwrite, rename or delete an audit record."""

	http_status_code = 403


@dataclass(frozen=True, slots=True)
class AuditActorContext:
	"""Verified company site, organization and authenticated actor of the current request."""

	site: str
	organization: str
	actor: str


@dataclass(frozen=True, slots=True)
class AuditEvent:
	"""Immutable specification of a new audit event to append to the site's history."""

	subject: str
	reference_doctype: str
	reference_name: str = ""
	status: str = "Success"
	content: str = ""
	event_code: str = ""
	approval_step: int | None = None

	@classmethod
	def activity(cls, code: str, doctype: str, name: str, *, approval_step: int | None = None) -> AuditEvent:
		return cls(ACTIVITY_MESSAGES[code][0], doctype, name, event_code=code, approval_step=approval_step)


@dataclass(frozen=True, slots=True)
class AuditEntry:
	"""Immutable receipt of one appended audit history record."""

	entry_id: str
	doctype: str
	site: str
	organization: str
	actor: str
	subject: str
	reference_doctype: str
	reference_name: str
	status: str
	content: str
	recorded_at: str


def _active_runtime(runtime: Any = None) -> Any:
	if runtime is not None:
		return runtime
	import frappe

	return frappe


def _default_now() -> Any:
	try:
		from frappe.utils import now_datetime
	except ModuleNotFoundError:
		return datetime.now()
	return now_datetime()


def _translate(runtime: Any, message: str) -> str:
	translator = getattr(runtime, "_", None)
	if not callable(translator):
		return message
	try:
		return translator(message, context=TRANSLATION_CONTEXT)
	except TypeError:
		return translator(message)


def _raise_tamper_error(runtime: Any, message: str) -> None:
	translated = _translate(runtime, message)
	permission_base = getattr(runtime, "PermissionError", PermissionError)
	if isinstance(permission_base, type) and issubclass(AuditHistoryTamperError, permission_base):
		exc_class: type[BaseException] = AuditHistoryTamperError
	elif isinstance(permission_base, type) and issubclass(permission_base, BaseException):
		exc_class = type(
			"AuditHistoryTamperError",
			(AuditHistoryTamperError, permission_base),
			{"http_status_code": 403},
		)
	else:
		exc_class = AuditHistoryTamperError
	throw_fn = getattr(runtime, "throw", None)
	if callable(throw_fn):
		throw_fn(translated, exc_class)
	raise exc_class(translated)


def _raise_validation_error(runtime: Any, message: str) -> None:
	translated = _translate(runtime, message)
	validation_base = getattr(runtime, "ValidationError", ValueError)
	throw_fn = getattr(runtime, "throw", None)
	if callable(throw_fn):
		throw_fn(translated, validation_base)
	raise validation_base(translated)


def _read_field(container: Any, field_name: str) -> Any:
	if isinstance(container, dict):
		return container.get(field_name)
	return getattr(container, field_name, None)


def _bounded_text(runtime: Any, raw_text: object, limit: int, *, required: bool) -> str:
	if raw_text is None and not required:
		return ""
	if not isinstance(raw_text, str):
		_raise_validation_error(runtime, "Audit event fields must be valid text.")
	cleaned = raw_text.strip()
	if (required and not cleaned) or len(cleaned) > limit:
		_raise_validation_error(runtime, "Audit event fields must be valid text.")
	return cleaned


def _declared_audit_doctypes(runtime: Any) -> frozenset[str]:
	hooks_fn = getattr(runtime, "get_hooks", None)
	installed_fn = getattr(runtime, "get_installed_apps", None)
	if not callable(hooks_fn) or not callable(installed_fn):
		return CORE_AUDIT_DOCTYPES
	installed_apps = installed_fn()
	if not isinstance(installed_apps, (list, tuple, set, frozenset)):
		return CORE_AUDIT_DOCTYPES
	discovered = set(CORE_AUDIT_DOCTYPES)
	for app_name in installed_apps:
		declared_hooks = hooks_fn(AUDIT_DOCTYPES_HOOK, app_name=app_name)
		if not isinstance(declared_hooks, (list, tuple, set, frozenset)):
			continue
		for declared in declared_hooks:
			if isinstance(declared, str) and declared.strip():
				discovered.add(declared.strip())
	return frozenset(discovered)


class FrappeAuditStore:
	"""Insert-only persistence adapter for the current site's audit history table."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _current_runtime(self) -> Any:
		return _active_runtime(self._runtime)

	def exists(self, doctype: str, entry_id: str) -> bool:
		if not isinstance(entry_id, str) or not entry_id.strip():
			return False
		database = getattr(self._current_runtime(), "db", None)
		exists_fn = getattr(database, "exists", None)
		if not callable(exists_fn):
			return False
		found = exists_fn(doctype, entry_id)
		return found is True or (isinstance(found, str) and bool(found.strip()))

	def append_record(self, record: dict[str, Any]) -> str:
		document = self._current_runtime().get_doc(**record)
		document.db_insert()
		return str(record["name"])


class FrappeAuditSiteContext:
	"""Resolves the active company site, organization and session-bound member on the server."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def current(self) -> AuditActorContext:
		active_runtime = _active_runtime(self._runtime)
		local_ctx = getattr(active_runtime, "local", None)
		if local_ctx is None or not hasattr(local_ctx, "site"):
			site = ""
		else:
			raw_site = getattr(local_ctx, "site", None)
			if not isinstance(raw_site, str) or not raw_site.strip():
				_raise_tamper_error(active_runtime, "Audit history requires an active company site.")
			site = raw_site.strip()

		session = getattr(local_ctx, "session", None) or getattr(active_runtime, "session", None)
		raw_actor = _read_field(session, "user")
		if not isinstance(raw_actor, str) or not raw_actor.strip() or raw_actor.strip() == "Guest":
			_raise_tamper_error(active_runtime, "Sign in to record an audit event.")
		actor = raw_actor.strip()

		session_fields = _read_field(session, "data")
		if isinstance(session_fields, dict):
			try:
				from platform_core.identity import session_policy

				site_key = session_policy.SITE_FIELD
				member_key = session_policy.MEMBER_FIELD
			except ModuleNotFoundError:
				site_key = "platform_site"
				member_key = "platform_member"
			if site_key in session_fields or member_key in session_fields:
				if session_fields.get(site_key) != site or session_fields.get(member_key) != actor:
					_raise_tamper_error(active_runtime, "Session belongs to another company site.")

		conf = getattr(active_runtime, "conf", None) or getattr(local_ctx, "conf", None) or {}
		raw_org = conf.get("keycloak_organization_id") if isinstance(conf, dict) else None
		organization = raw_org.strip() if isinstance(raw_org, str) else ""
		return AuditActorContext(site=site, organization=organization, actor=actor)


class AuditHistory:
	"""Append-only audit history service with constructor-injected collaborators (CC-204)."""

	def __init__(
		self,
		*,
		store: Any = None,
		site_context: Any = None,
		clock: Callable[[], Any] | None = None,
		id_factory: Callable[[], str] | None = None,
		audit_doctypes_reader: Callable[[], frozenset[str]] | None = None,
		runtime: Any = None,
	) -> None:
		self._runtime = runtime
		self._store = FrappeAuditStore(runtime) if store is None else store
		self._site_context = FrappeAuditSiteContext(runtime) if site_context is None else site_context
		self._clock = _default_now if clock is None else clock
		self._id_factory = (lambda: uuid4().hex) if id_factory is None else id_factory
		self._audit_doctypes_reader = (
			(lambda: _declared_audit_doctypes(self._current_runtime()))
			if audit_doctypes_reader is None
			else audit_doctypes_reader
		)

	def _current_runtime(self) -> Any:
		return _active_runtime(self._runtime)

	@classmethod
	def for_runtime(cls, runtime: Any = None) -> AuditHistory:
		return cls(runtime=runtime)

	@classmethod
	def current(cls) -> AuditHistory:
		return cls()

	def audit_doctypes(self) -> frozenset[str]:
		return CORE_AUDIT_DOCTYPES | frozenset(self._audit_doctypes_reader())

	def is_audit_doctype(self, doctype: object) -> bool:
		return isinstance(doctype, str) and doctype.strip() in self.audit_doctypes()

	def append(self, event: AuditEvent, *, actor: str | None = None) -> AuditEntry:
		active_runtime = self._current_runtime()
		if not isinstance(event, AuditEvent):
			_raise_validation_error(active_runtime, "Audit event fields must be valid text.")
		subject = _bounded_text(active_runtime, event.subject, MAX_IDENTIFIER_LENGTH, required=True)
		reference_doctype = _bounded_text(
			active_runtime, event.reference_doctype, MAX_IDENTIFIER_LENGTH, required=True
		)
		reference_name = _bounded_text(
			active_runtime, event.reference_name, MAX_IDENTIFIER_LENGTH, required=bool(event.event_code)
		)
		content = _bounded_text(active_runtime, event.content, MAX_CONTENT_LENGTH, required=False)
		if event.event_code and (
			event.event_code not in ACTIVITY_MESSAGES or ACTIVITY_MESSAGES[event.event_code][0] != subject
		):
			_raise_validation_error(active_runtime, "Audit event fields must be valid text.")
		parameters: list[str | int] = [reference_name]
		if event.event_code == "record.approval_step":
			if type(event.approval_step) is not int or event.approval_step < 1:
				_raise_validation_error(active_runtime, "Audit event fields must be valid text.")
			parameters.append(event.approval_step)
		elif event.approval_step is not None:
			_raise_validation_error(active_runtime, "Audit event fields must be valid text.")
		if event.status not in ALLOWED_STATUSES:
			_raise_validation_error(active_runtime, "Audit event fields must be valid text.")

		context = self._site_context.current()
		if actor is not None and actor != context.actor:
			_raise_tamper_error(active_runtime, "Audit actor must match the authenticated session user.")

		entry_id = _bounded_text(active_runtime, self._id_factory(), MAX_IDENTIFIER_LENGTH, required=True)
		if self._store.exists(AUDIT_LOG_DOCTYPE, entry_id):
			_raise_tamper_error(
				active_runtime, "Audit history records are append-only and cannot be modified."
			)

		recorded_moment = self._clock()
		record: dict[str, Any] = {
			"doctype": AUDIT_LOG_DOCTYPE,
			"name": entry_id,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"subject": subject,
			"status": event.status,
			"user": context.actor,
			"communication_date": recorded_moment,
		}
		if content:
			record["content"] = content
		self._store.append_record(record)
		if event.event_code:
			self._store.append_record(
				{
					"doctype": ACTIVITY_DOCTYPE,
					"name": entry_id,
					"reference_doctype": reference_doctype,
					"reference_name": reference_name,
					"event_code": event.event_code,
					"parameters": json.dumps(parameters, ensure_ascii=False),
					"recorded_at": recorded_moment,
				}
			)
		return AuditEntry(
			entry_id=entry_id,
			doctype=AUDIT_LOG_DOCTYPE,
			site=context.site,
			organization=context.organization,
			actor=context.actor,
			subject=subject,
			reference_doctype=reference_doctype,
			reference_name=reference_name,
			status=event.status,
			content=content,
			recorded_at=str(recorded_moment),
		)

	def refuse_update_request(self, doctype: object) -> None:
		if self.is_audit_doctype(doctype):
			_raise_tamper_error(
				self._current_runtime(), "Audit history records are append-only and cannot be modified."
			)

	def guard_document_write(self, doc: Any, method: str | None = None) -> None:
		doctype = getattr(doc, "doctype", None)
		if not self.is_audit_doctype(doctype):
			return
		active_runtime = self._current_runtime()
		if method in MUTATION_EVENTS:
			_raise_tamper_error(
				active_runtime, "Audit history records are append-only and cannot be modified."
			)
		if method == "on_trash":
			flags = getattr(doc, "flags", None)
			if doctype == "PLT AI Action Log" and getattr(flags, "retention_purge", False):
				return
			_raise_tamper_error(
				active_runtime, "Audit history records are append-only and cannot be deleted."
			)

		is_new_fn = getattr(doc, "is_new", None)
		is_new_record = bool(is_new_fn()) if callable(is_new_fn) else True
		before_save_fn = getattr(doc, "get_doc_before_save", None)
		previous_doc = before_save_fn() if callable(before_save_fn) else None
		record_name = getattr(doc, "name", None)
		already_stored = (
			isinstance(record_name, str)
			and bool(record_name.strip())
			and self._store.exists(doctype, record_name)
		)
		if not is_new_record or previous_doc is not None or already_stored:
			_raise_tamper_error(
				active_runtime, "Audit history records are append-only and cannot be modified."
			)


def append_audit_event(event: AuditEvent, *, actor: str | None = None, runtime: Any = None) -> AuditEntry:
	"""Append one verified audit event to the current company site's audit history."""
	return AuditHistory.for_runtime(runtime).append(event, actor=actor)


def refuse_audit_history_update(doctype: object, *, runtime: Any = None) -> None:
	"""Block an update request targeting an append-only audit history record type."""
	AuditHistory.for_runtime(runtime).refuse_update_request(doctype)


def enforce_append_only_audit(doc: Any, method: str | None = None, *, runtime: Any = None) -> None:
	"""Block post-hoc updates, renames, cancellations or deletions on audit history records."""
	AuditHistory.for_runtime(runtime).guard_document_write(doc, method)
