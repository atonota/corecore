# SPDX-License-Identifier: MIT
"""Constructor-injected customer support domain services and Frappe adapters (CC-P234, SA-30).

Provides three tenant-scoped customer ticket operations:

- `add_reply`: idempotent customer reply delivery to the company's Helpdesk ticket.
- `upload_attachment_chunk`: idempotent, private-only chunked attachment upload built on
  `ResumableUploadService` (`platform_core.access.files`) and `FileContentVerifier`
  (`platform_core.upload_guard`).
- `update_ticket`: optimistic version-checked ticket editing built on `update_with_version`
  (`platform_core.version_check`), returning HTTP 409 `VersionConflictError` on stale edits.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Protocol
from uuid import uuid4

import frappe

from platform_core.access import files as access_files
from platform_core.idempotency import write_guard
from platform_core.identity import site_membership
from platform_core.site_guard import normalize_site_name, verify_current_request
from platform_core.upload_guard import (
	ContentMismatchError,
	DisallowedContentTypeError,
	FileContentInspector,
	FileContentVerifier,
	SiteAllowedFileTypes,
)
from platform_core.version_check import update_with_version

TICKET_DOCTYPE = "HD Ticket"
FILE_DOCTYPE = "File"
TRANSLATION_CONTEXT = "platform_core.support"
MAX_TICKET_ID_LENGTH = 140
MAX_SUBJECT_LENGTH = 140
MAX_MESSAGE_LENGTH = 20000
MAX_ATTACHMENTS_PER_REPLY = 20
CUSTOMER_EDITABLE_STATUSES = frozenset({"Open", "Closed"})
FILE_KEY_SUBFOLDER = ".support_file_keys"


def _translate(message: str) -> str:
	return frappe._(message, context=TRANSLATION_CONTEXT)


def _deny_access(message: str = "Not permitted.") -> NoReturn:
	frappe.throw(_translate(message), frappe.PermissionError)


def _reject_validation(message: str) -> NoReturn:
	frappe.throw(_translate(message), frappe.ValidationError)


def _clean_identifier(raw_text: object, *, max_length: int = MAX_TICKET_ID_LENGTH) -> str:
	if not isinstance(raw_text, str):
		return ""
	trimmed = raw_text.strip()
	if not trimmed or len(trimmed) > max_length or "\x00" in trimmed or "/" in trimmed or "\\" in trimmed:
		return ""
	return trimmed


@dataclass(frozen=True, slots=True)
class TenantSupportScope:
	"""Verified server-side company, site and authenticated user context."""

	company: str
	site: str
	user: str


@dataclass(frozen=True, slots=True)
class SupportTicketRecord:
	"""Snapshot of a Helpdesk ticket verified against tenant company and site metadata."""

	name: str
	company: str
	site: str
	subject: str
	description: str
	status: str
	modified: str


@dataclass(frozen=True, slots=True)
class TicketReplyRecord:
	"""Customer reply recorded against a Helpdesk ticket."""

	name: str
	ticket: str
	message: str
	author: str
	attachments: tuple[str, ...] = ()

	def to_dict(self) -> dict[str, object]:
		return {
			"name": self.name,
			"ticket": self.ticket,
			"message": self.message,
			"author": self.author,
			"attachments": list(self.attachments),
		}


class SupportScopeGateway(Protocol):
	"""Server-side company, site, membership and ticket permission collaborator."""

	def require_scope(self) -> TenantSupportScope:
		"""Verify active site, company membership and Helpdesk availability."""

	def require_ticket_access(self, ticket_name: str) -> TenantSupportScope:
		"""Verify active scope plus read and write permission on `ticket_name`."""


class HelpdeskTicketGateway(Protocol):
	"""Helpdesk persistence collaborator injected into `CustomerSupportService`."""

	def read_ticket(self, ticket_name: str) -> SupportTicketRecord | None:
		"""Return ticket metadata for `ticket_name`, or `None` when absent."""

	def verify_private_attachments(
		self,
		ticket_name: str,
		attachment_ids: Sequence[str],
	) -> tuple[str, ...]:
		"""Verify that each file identifier is a private File attached to `ticket_name`."""

	def create_reply(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		message: str,
		attachments: tuple[str, ...],
	) -> TicketReplyRecord:
		"""Record a customer reply on `ticket_name` in Helpdesk."""

	def update_ticket_with_version(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		version: str,
		changes: dict[str, str],
	) -> dict[str, str]:
		"""Apply `changes` to `ticket_name` only when `version` matches current `modified`."""


class ChunkUploadKeyStore(Protocol):
	"""Maps a client `(site, company, user, ticket, file_key)` tuple to an `upload_id`."""

	def resolve_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> str | None:
		"""Return the open `upload_id` bound to `file_key`, if any."""

	def bind_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
		upload_id: str,
	) -> None:
		"""Bind `file_key` to `upload_id` for subsequent chunks."""

	def remove_binding(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> None:
		"""Delete any binding for `file_key` after completion or rejection."""


class FrappeSupportScopeGateway:
	"""Production `SupportScopeGateway` enforcing site guard, company membership and permissions."""

	def require_scope(self) -> TenantSupportScope:
		verify_current_request(after_auth=True)
		session = getattr(frappe.local, "session", None)
		raw_user = (
			getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
		)
		user = str(raw_user or "").strip()
		site = normalize_site_name(getattr(frappe.local, "site", None))
		company = site_membership.site_organization()
		if not user or user == "Guest" or not site or not company:
			_deny_access()
		if user != "Administrator" and not site_membership.active_membership(user, company):
			_deny_access()
		installed_apps = frappe.get_installed_apps()
		if "helpdesk" not in installed_apps and not frappe.db.exists("DocType", TICKET_DOCTYPE):
			_reject_validation("Support is unavailable on this site.")
		return TenantSupportScope(company=company, site=site, user=user)

	def require_ticket_access(self, ticket_name: str) -> TenantSupportScope:
		scope = self.require_scope()
		readable = bool(frappe.has_permission(TICKET_DOCTYPE, "read", doc=ticket_name, user=scope.user))
		writable = bool(frappe.has_permission(TICKET_DOCTYPE, "write", doc=ticket_name, user=scope.user))
		if not (readable and writable):
			_deny_access()
		return scope


class SupportUploadAccessGateway:
	"""`UploadAccessGateway` enforcing private ticket attachments and `upload_guard` verification."""

	def __init__(
		self,
		*,
		scope_gateway: SupportScopeGateway,
		helpdesk_gateway: HelpdeskTicketGateway,
		content_verifier: FileContentVerifier | None = None,
	) -> None:
		if scope_gateway is None or helpdesk_gateway is None:
			raise TypeError("SupportUploadAccessGateway requires scope_gateway and helpdesk_gateway.")
		self._scope_gateway = scope_gateway
		self._helpdesk_gateway = helpdesk_gateway
		self._content_verifier = content_verifier or FileContentVerifier(
			SiteAllowedFileTypes(),
			FileContentInspector(),
		)

	def active_site(self) -> str:
		return normalize_site_name(getattr(frappe.local, "site", None))

	def current_user(self) -> str:
		session = getattr(frappe.local, "session", None)
		raw_user = (
			getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
		)
		return str(raw_user or "Guest")

	def max_file_size(self) -> int:
		return access_files.get_max_file_size()

	def deny(self, message: str) -> NoReturn:
		frappe.throw(frappe._(message, context=access_files.TRANSLATION_CONTEXT), frappe.PermissionError)

	def reject_input(self, message: str, *format_args: object) -> NoReturn:
		translated = frappe._(message, context=access_files.TRANSLATION_CONTEXT)
		if format_args:
			translated = translated.format(*format_args)
		frappe.throw(translated, frappe.ValidationError)

	def authorize_upload(
		self,
		*,
		company_site: str,
		user: str,
		is_private: bool,
		attached_to_doctype: str | None,
		attached_to_name: str | None,
	) -> None:
		if not is_private:
			_deny_access()
		if attached_to_doctype != TICKET_DOCTYPE or not attached_to_name:
			_deny_access()
		scope = self._scope_gateway.require_ticket_access(attached_to_name)
		if normalize_site_name(company_site) != scope.site or user != scope.user:
			_deny_access()
		ticket_record = self._helpdesk_gateway.read_ticket(attached_to_name)
		if (
			ticket_record is None
			or ticket_record.company != scope.company
			or normalize_site_name(ticket_record.site) != scope.site
		):
			_deny_access()

	def verify_file_content(self, *, file_name: str, content: bytes) -> None:
		from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

		try:
			self._content_verifier.verify(file_name, content)
		except ContentMismatchError:
			extension = os.path.splitext(file_name or "")[1].lstrip(".").upper()
			frappe.throw(
				_translate("The content of the file does not match the {0} file type.").format(extension),
				FileTypeNotAllowed,
			)
		except DisallowedContentTypeError as disallowed:
			frappe.throw(
				_translate("The {0} file type is not allowed.").format(disallowed.detected_type),
				FileTypeNotAllowed,
			)


class DirectoryChunkUploadKeyStore:
	"""Stores temporary `(site, company, user, ticket, file_key) -> upload_id` bindings on disk."""

	def __init__(self, directory_resolver: Callable[[], Path] | None = None) -> None:
		self._directory_resolver = directory_resolver or self._default_directory

	@staticmethod
	def _default_directory() -> Path:
		return Path(frappe.get_site_path("private", access_files.UPLOAD_FOLDER))

	def _binding_path(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> Path:
		raw_material = "\n".join((scope.site, scope.company, scope.user, ticket_name, file_key))
		binding_digest = hashlib.sha256(raw_material.encode("utf-8")).hexdigest()
		base_dir = (self._directory_resolver().resolve() / FILE_KEY_SUBFOLDER).resolve()
		return base_dir / f"{binding_digest}.json"

	def resolve_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> str | None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		if not binding_file.is_file():
			return None
		try:
			payload = json.loads(binding_file.read_text(encoding="utf-8"))
		except (OSError, ValueError):
			return None
		candidate_id = payload.get("upload_id") if isinstance(payload, dict) else None
		if isinstance(candidate_id, str) and access_files.UPLOAD_ID_PATTERN.fullmatch(candidate_id):
			return candidate_id
		return None

	def bind_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
		upload_id: str,
	) -> None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		parent_dir = binding_file.parent
		parent_dir.mkdir(parents=True, exist_ok=True)
		staging_file = parent_dir / f".part-{uuid4().hex}"
		encoded = json.dumps({"upload_id": upload_id}, separators=(",", ":")).encode("utf-8")
		try:
			staging_file.write_bytes(encoded)
			os.replace(staging_file, binding_file)
		except BaseException:
			if staging_file.exists():
				staging_file.unlink(missing_ok=True)
			raise

	def remove_binding(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		if binding_file.exists():
			binding_file.unlink(missing_ok=True)


class FrappeHelpdeskTicketGateway:
	"""Production `HelpdeskTicketGateway` backed by Helpdesk `HD Ticket` and `File` records."""

	def read_ticket(self, ticket_name: str) -> SupportTicketRecord | None:
		if not frappe.db.exists(TICKET_DOCTYPE, ticket_name):
			return None
		doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
		return SupportTicketRecord(
			name=str(doc.name),
			company=str(getattr(doc, "custom_platform_company", "") or ""),
			site=normalize_site_name(getattr(doc, "custom_platform_site", "") or ""),
			subject=str(getattr(doc, "subject", "") or ""),
			description=str(getattr(doc, "description", "") or ""),
			status=str(getattr(doc, "status", "") or ""),
			modified=str(doc.modified),
		)

	def verify_private_attachments(
		self,
		ticket_name: str,
		attachment_ids: Sequence[str],
	) -> tuple[str, ...]:
		verified: list[str] = []
		for file_id in attachment_ids:
			if not frappe.db.exists(FILE_DOCTYPE, file_id):
				_deny_access()
			file_doc = frappe.get_doc(FILE_DOCTYPE, file_id)
			if (
				not bool(file_doc.get("is_private"))
				or file_doc.get("attached_to_doctype") != TICKET_DOCTYPE
				or str(file_doc.get("attached_to_name") or "") != ticket_name
				or not frappe.has_permission(FILE_DOCTYPE, "read", doc=file_doc)
			):
				_deny_access()
			verified.append(str(file_doc.name))
		return tuple(verified)

	def create_reply(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		message: str,
		attachments: tuple[str, ...],
	) -> TicketReplyRecord:
		ticket_doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
		if (
			str(getattr(ticket_doc, "custom_platform_company", "") or "") != scope.company
			or normalize_site_name(getattr(ticket_doc, "custom_platform_site", "") or "") != scope.site
		):
			_deny_access()
		ticket_doc.check_permission("write")

		escaped_body = html.escape(message, quote=True)
		contact_reply = getattr(ticket_doc, "create_communication_via_contact", None)
		if callable(contact_reply):
			created_entry = contact_reply(escaped_body)
			reply_name = str(getattr(created_entry, "name", "") or uuid4().hex)
		else:
			comment_doc = ticket_doc.add_comment("Comment", text=escaped_body)
			reply_name = str(getattr(comment_doc, "name", "") or uuid4().hex)

		return TicketReplyRecord(
			name=reply_name,
			ticket=str(ticket_doc.name),
			message=message,
			author=scope.user,
			attachments=attachments,
		)

	def update_ticket_with_version(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		version: str,
		changes: dict[str, str],
	) -> dict[str, str]:
		snapshot = self.read_ticket(ticket_name)
		if (
			snapshot is None
			or snapshot.company != scope.company
			or normalize_site_name(snapshot.site) != scope.site
		):
			_deny_access()

		def verify_locked_ticket(locked_doc, requested_changes: dict[str, str]) -> dict[str, str]:
			if (
				str(getattr(locked_doc, "custom_platform_company", "") or "") != scope.company
				or normalize_site_name(getattr(locked_doc, "custom_platform_site", "") or "") != scope.site
			):
				_deny_access()
			return requested_changes

		return update_with_version(
			TICKET_DOCTYPE,
			ticket_name,
			version,
			changes,
			prepare=verify_locked_ticket,
		)


class CustomerSupportService:
	"""Domain coordinator for support ticket replies, private attachments and versioned updates."""

	def __init__(
		self,
		*,
		scope_gateway: SupportScopeGateway,
		helpdesk_gateway: HelpdeskTicketGateway,
		upload_service: access_files.ResumableUploadService,
		idempotency_service: write_guard.WriteIdempotencyService,
		chunk_store: access_files.UploadChunkStore | None = None,
		file_key_store: ChunkUploadKeyStore | None = None,
	) -> None:
		if (
			scope_gateway is None
			or helpdesk_gateway is None
			or upload_service is None
			or idempotency_service is None
		):
			raise TypeError(
				"CustomerSupportService requires scope_gateway, helpdesk_gateway, upload_service and idempotency_service."
			)
		self._scope_gateway = scope_gateway
		self._helpdesk_gateway = helpdesk_gateway
		self._upload_service = upload_service
		self._idempotency_service = idempotency_service
		self._chunk_store = chunk_store
		self._file_key_store = file_key_store

	def _require_owned_ticket(self, raw_ticket: object) -> tuple[TenantSupportScope, SupportTicketRecord]:
		scope = self._scope_gateway.require_scope()
		clean_ticket = _clean_identifier(raw_ticket)
		if not clean_ticket:
			_reject_validation("Enter a valid support ticket identifier.")
		self._scope_gateway.require_ticket_access(clean_ticket)
		ticket_record = self._helpdesk_gateway.read_ticket(clean_ticket)
		if (
			ticket_record is None
			or ticket_record.company != scope.company
			or normalize_site_name(ticket_record.site) != scope.site
		):
			_deny_access()
		return scope, ticket_record

	@staticmethod
	def _normalize_attachments(raw_attachments: object) -> tuple[str, ...]:
		if raw_attachments is None:
			return ()
		parsed_list: object = raw_attachments
		if isinstance(raw_attachments, str):
			trimmed = raw_attachments.strip()
			if not trimmed:
				return ()
			try:
				parsed_list = json.loads(trimmed)
			except ValueError:
				_reject_validation("Attachment list is not valid.")
		if not isinstance(parsed_list, (list, tuple)):
			_reject_validation("Attachment list is not valid.")
		if len(parsed_list) > MAX_ATTACHMENTS_PER_REPLY:
			_reject_validation("Attachment list is not valid.")
		normalized: list[str] = []
		seen_ids: set[str] = set()
		for raw_id in parsed_list:
			clean_id = _clean_identifier(raw_id)
			if not clean_id:
				_reject_validation("Attachment list is not valid.")
			if clean_id not in seen_ids:
				seen_ids.add(clean_id)
				normalized.append(clean_id)
		return tuple(normalized)

	def add_reply(
		self,
		*,
		ticket: str,
		message: str,
		attachments: Sequence[str] | str | None = None,
		idempotency_key: str | None = None,
		request_payload: Mapping[str, object] | None = None,
	) -> dict[str, object]:
		scope, ticket_record = self._require_owned_ticket(ticket)
		if not isinstance(message, str) or "\x00" in message or not message.strip():
			_reject_validation("Enter a reply message.")
		clean_message = message.strip()
		if len(clean_message) > MAX_MESSAGE_LENGTH:
			_reject_validation("Reply message is too long.")

		attachment_ids = self._normalize_attachments(attachments)
		verified_attachments = (
			self._helpdesk_gateway.verify_private_attachments(ticket_record.name, attachment_ids)
			if attachment_ids
			else ()
		)

		effective_payload = (
			dict(request_payload)
			if request_payload is not None
			else {
				"ticket": ticket_record.name,
				"message": clean_message,
				"attachments": list(verified_attachments),
			}
		)

		def perform_reply() -> dict[str, object]:
			created = self._helpdesk_gateway.create_reply(
				scope=scope,
				ticket_name=ticket_record.name,
				message=clean_message,
				attachments=verified_attachments,
			)
			return created.to_dict()

		replied = self._idempotency_service.execute(
			organization=scope.site,
			account=scope.user,
			operation="platform_core.api.support.add_reply",
			key=idempotency_key,
			payload=effective_payload,
			action=perform_reply,
		)
		return dict(replied)  # type: ignore[arg-type]

	def upload_attachment_chunk(
		self,
		*,
		ticket: str,
		chunk_bytes: bytes,
		chunk_index: int = 0,
		chunk_count: int | None = None,
		total_size: int | None = None,
		file_name: str | None = None,
		upload_id: str | None = None,
		file_key: str | None = None,
		idempotency_key: str | None = None,
		request_payload: Mapping[str, object] | None = None,
	) -> dict[str, object]:
		scope, ticket_record = self._require_owned_ticket(ticket)
		if not isinstance(chunk_bytes, bytes) or not chunk_bytes:
			_reject_validation("Expected base64 chunk content or an uploaded chunk file.")

		clean_file_key: str | None = None
		if file_key is not None:
			clean_file_key = _clean_identifier(file_key)
			if not clean_file_key:
				_reject_validation("File key is not valid.")

		clean_upload_id: str | None = None
		if upload_id is not None:
			if not isinstance(upload_id, str) or not access_files.UPLOAD_ID_PATTERN.fullmatch(
				upload_id.strip()
			):
				_deny_access()
			clean_upload_id = upload_id.strip()

		chunk_digest = hashlib.sha256(chunk_bytes).hexdigest()
		effective_payload = (
			dict(request_payload)
			if request_payload is not None
			else {
				"ticket": ticket_record.name,
				"file_name": file_name,
				"chunk_index": chunk_index,
				"chunk_count": chunk_count,
				"total_size": total_size,
				"upload_id": clean_upload_id,
				"file_key": clean_file_key,
				"chunk_sha256": chunk_digest,
			}
		)

		def perform_chunk_upload() -> dict[str, object]:
			active_upload_id = clean_upload_id
			if active_upload_id is None and clean_file_key is not None and self._file_key_store is not None:
				active_upload_id = self._file_key_store.resolve_upload_id(
					scope=scope,
					ticket_name=ticket_record.name,
					file_key=clean_file_key,
				)

			if active_upload_id is not None and self._chunk_store is not None:
				existing_session = self._chunk_store.read_session(scope.site, active_upload_id)
				if existing_session is None:
					if clean_upload_id is not None:
						_deny_access()
					active_upload_id = None
				elif (
					not existing_session.is_private
					or existing_session.owner != scope.user
					or existing_session.attached_to_doctype != TICKET_DOCTYPE
					or existing_session.attached_to_name != ticket_record.name
				):
					_deny_access()

			if active_upload_id is None:
				resolved_count = 1 if chunk_count is None else chunk_count
				resolved_total = (
					len(chunk_bytes) if total_size is None and resolved_count == 1 else total_size
				)
				started = self._upload_service.start_upload(
					file_name=file_name or "",
					chunk_count=resolved_count,  # type: ignore[arg-type]
					total_size=resolved_total,  # type: ignore[arg-type]
					is_private=True,
					attached_to_doctype=TICKET_DOCTYPE,
					attached_to_name=ticket_record.name,
				)
				active_upload_id = started.upload_id
				if clean_file_key is not None and self._file_key_store is not None:
					self._file_key_store.bind_upload_id(
						scope=scope,
						ticket_name=ticket_record.name,
						file_key=clean_file_key,
						upload_id=active_upload_id,
					)

			progress = self._upload_service.store_chunk(
				upload_id=active_upload_id,
				chunk_index=chunk_index,
				content=chunk_bytes,
				chunk_company_site=scope.site,
			)
			summary: dict[str, object] = {
				"upload_id": progress.upload_id,
				"ticket": ticket_record.name,
				"chunk_index": chunk_index,
				"chunk_count": progress.chunk_count,
				"chunk_sha256": chunk_digest,
				"received_chunks": list(progress.received_chunks),
				"missing_chunks": list(progress.missing_chunks),
				"complete": progress.complete,
				"is_private": True,
			}
			if not progress.complete:
				return summary

			try:
				completed = self._upload_service.complete_upload(upload_id=active_upload_id)
			except BaseException:
				if self._chunk_store is not None:
					self._chunk_store.remove_session(scope.site, active_upload_id)
				if clean_file_key is not None and self._file_key_store is not None:
					self._file_key_store.remove_binding(
						scope=scope,
						ticket_name=ticket_record.name,
						file_key=clean_file_key,
					)
				raise

			if clean_file_key is not None and self._file_key_store is not None:
				self._file_key_store.remove_binding(
					scope=scope,
					ticket_name=ticket_record.name,
					file_key=clean_file_key,
				)
			if not completed.is_private:
				_deny_access()
			summary.update(
				{
					"file_id": completed.file_id,
					"file_name": completed.file_name,
					"file_url": completed.file_url,
					"file_size": completed.file_size,
					"content_hash": completed.content_hash,
					"attached_to_doctype": TICKET_DOCTYPE,
					"attached_to_name": ticket_record.name,
				}
			)
			return summary

		stored = self._idempotency_service.execute(
			organization=scope.site,
			account=scope.user,
			operation="platform_core.api.support.upload_attachment_chunk",
			key=idempotency_key,
			payload=effective_payload,
			action=perform_chunk_upload,
		)
		return dict(stored)  # type: ignore[arg-type]

	def update_ticket(
		self,
		*,
		ticket: str,
		version: str,
		subject: str | None = None,
		description: str | None = None,
		status: str | None = None,
	) -> dict[str, str]:
		scope, ticket_record = self._require_owned_ticket(ticket)
		if not isinstance(version, str) or not version.strip():
			_reject_validation("Enter the current ticket version.")
		clean_version = version.strip()

		changes: dict[str, str] = {}
		if subject is not None:
			if not isinstance(subject, str) or "\x00" in subject or not subject.strip():
				_reject_validation("Enter a valid ticket subject.")
			trimmed_subject = subject.strip()
			if len(trimmed_subject) > MAX_SUBJECT_LENGTH:
				_reject_validation("Enter a valid ticket subject.")
			changes["subject"] = trimmed_subject

		if description is not None:
			if not isinstance(description, str) or "\x00" in description or not description.strip():
				_reject_validation("Enter a valid ticket description.")
			trimmed_description = description.strip()
			if len(trimmed_description) > MAX_MESSAGE_LENGTH:
				_reject_validation("Enter a valid ticket description.")
			changes["description"] = trimmed_description

		if status is not None:
			if not isinstance(status, str) or status.strip() not in CUSTOMER_EDITABLE_STATUSES:
				_reject_validation("Ticket status must be Open or Closed.")
			changes["status"] = status.strip()

		if not changes:
			_reject_validation("Enter at least one ticket field to update.")

		return self._helpdesk_gateway.update_ticket_with_version(
			scope=scope,
			ticket_name=ticket_record.name,
			version=clean_version,
			changes=changes,
		)


def default_customer_support_service() -> CustomerSupportService:
	"""Construct `CustomerSupportService` wired to the active Frappe site adapters."""
	scope_gateway = FrappeSupportScopeGateway()
	helpdesk_gateway = FrappeHelpdeskTicketGateway()
	chunk_store = access_files.SiteDirectoryChunkStore()
	upload_access = SupportUploadAccessGateway(
		scope_gateway=scope_gateway,
		helpdesk_gateway=helpdesk_gateway,
	)
	upload_service = access_files.ResumableUploadService(
		access_gateway=upload_access,
		chunk_store=chunk_store,
		file_writer=access_files.FrappeAssembledFileWriter(),
	)
	return CustomerSupportService(
		scope_gateway=scope_gateway,
		helpdesk_gateway=helpdesk_gateway,
		upload_service=upload_service,
		idempotency_service=write_guard.site_write_idempotency_service(),
		chunk_store=chunk_store,
		file_key_store=DirectoryChunkUploadKeyStore(),
	)
