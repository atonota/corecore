# SPDX-License-Identifier: MIT
"""Constructor-injected customer support domain services and Frappe adapters (CC-P234, CC-P315, SA-30, CC-P495).

Provides five tenant-scoped customer ticket operations:

- `create_ticket`: idempotent ticket creation enriching the ticket with the customer's language and
  time zone from user settings and routing it to a follow-the-sun queue from configuration.
- `list_tickets` (CC-P233): paged summaries of the company tickets the caller may read on this site.
- `add_reply`: idempotent customer reply delivery to the company's Helpdesk ticket.
- `upload_attachment_chunk`: idempotent, private-only chunked attachment upload built on
  `ResumableUploadService` (`platform_core.access.files`) and `FileContentVerifier`
  (`platform_core.upload_guard`).
- `update_ticket`: optimistic version-checked ticket editing built on `update_with_version`
  (`platform_core.version_check`), returning HTTP 409 `VersionConflictError` on stale edits.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence

import frappe

from platform_core.access import files as access_files
from platform_core.idempotency import write_guard

# Callers and tests reach the membership adapter through this module.
from platform_core.identity import site_membership
from platform_core.site_guard import normalize_site_name
from platform_core.support_adapters import (
	ContractOpenLanguageDirectory,
	DirectoryChunkUploadKeyStore,
	FileSupportQueueConfigLoader,
	FrappeCustomerLocaleReader,
	FrappeHelpdeskTicketGateway,
	FrappeSupportScopeGateway,
	SupportQueueRouter,
	SupportUploadAccessGateway,
	SystemSupportClock,
)

# Re-export the public names that callers import from this module.
from platform_core.support_queue_config import (
	ALLOWED_CREATE_FIELDS,
	CLOCK_HHMM_PATTERN,
	COMMUNICATION_DOCTYPE,
	CUSTOMER_EDITABLE_STATUSES,
	DEFAULT_CUSTOMER_LANGUAGE,
	DEFAULT_CUSTOMER_TIME_ZONE,
	DEFAULT_SUPPORT_QUEUES_FILE,
	DEFAULT_TICKET_PAGE_LENGTH,
	FALLBACK_OPEN_LANGUAGES,
	FILE_DOCTYPE,
	FILE_KEY_SUBFOLDER,
	HELPDESK_APP,
	LANGUAGE_TAG_PATTERN,
	LOCALES_CONTRACT_FILENAME,
	MAX_ATTACHMENTS_PER_REPLY,
	MAX_MESSAGE_LENGTH,
	MAX_SUBJECT_LENGTH,
	MAX_TICKET_ID_LENGTH,
	MAX_TICKET_MESSAGES,
	MAX_TICKET_PAGE_LENGTH,
	QUEUE_IDENTIFIER_PATTERN,
	QUEUE_RULE_KEYS,
	SUPPORT_QUEUES_FILENAME,
	TICKET_DOCTYPE,
	TIME_ZONE_PATTERN,
	TOP_LEVEL_QUEUE_CONFIG_KEYS,
	TRANSLATION_CONTEXT,
	WEEKDAY_NAMES,
	CustomerLocaleProfile,
	DuplicateSupportQueueKeyError,
	QueueRoutingDecision,
	SupportQueueConfig,
	SupportQueueConfigError,
	SupportQueueRule,
	check_support_queue_config,
	is_valid_time_zone,
	load_support_queue_config,
	normalize_language_tag,
	read_support_queue_config_file,
)
from platform_core.support_records import (
	ChunkUploadKeyStore,
	CustomerLocaleReader,
	HelpdeskTicketGateway,
	OpenLanguageDirectory,
	SupportClock,
	SupportMessageRecord,
	SupportQueueConfigSource,
	SupportScopeGateway,
	SupportTicketRecord,
	SupportUnavailableError,
	TenantSupportScope,
	TicketReplyRecord,
	_clean_identifier,
	_deny_access,
	_reject_validation,
	require_helpdesk_installed,
)


class CustomerSupportService:
	"""Domain coordinator for ticket creation, replies, private attachments and versioned updates."""

	def __init__(
		self,
		*,
		scope_gateway: SupportScopeGateway,
		helpdesk_gateway: HelpdeskTicketGateway,
		upload_service: access_files.ResumableUploadService,
		idempotency_service: write_guard.WriteIdempotencyService,
		chunk_store: access_files.UploadChunkStore | None = None,
		file_key_store: ChunkUploadKeyStore | None = None,
		locale_reader: CustomerLocaleReader | None = None,
		queue_router: SupportQueueRouter | None = None,
		clock: SupportClock | None = None,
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
		self._locale_reader: CustomerLocaleReader = (
			FrappeCustomerLocaleReader() if locale_reader is None else locale_reader
		)
		self._queue_router: SupportQueueRouter = (
			SupportQueueRouter(
				config_source=FileSupportQueueConfigLoader(),
				language_directory=ContractOpenLanguageDirectory(),
			)
			if queue_router is None
			else queue_router
		)
		self._clock: SupportClock = SystemSupportClock() if clock is None else clock

	def create_ticket(
		self,
		*,
		subject: str,
		description: str,
		idempotency_key: str | None = None,
		request_payload: Mapping[str, object] | None = None,
	) -> dict[str, object]:
		scope = self._scope_gateway.require_create_scope()
		if request_payload is not None:
			unexpected_fields = set(request_payload) - ALLOWED_CREATE_FIELDS
			if unexpected_fields:
				_reject_validation("Unexpected ticket fields are not allowed.")
		if not isinstance(subject, str) or "\x00" in subject or not subject.strip():
			_reject_validation("Enter a valid ticket subject.")
		clean_subject = subject.strip()
		if len(clean_subject) > MAX_SUBJECT_LENGTH:
			_reject_validation("Enter a valid ticket subject.")
		if not isinstance(description, str) or "\x00" in description or not description.strip():
			_reject_validation("Enter a valid ticket description.")
		clean_description = description.strip()
		if len(clean_description) > MAX_MESSAGE_LENGTH:
			_reject_validation("Enter a valid ticket description.")

		effective_payload = (
			dict(request_payload)
			if request_payload is not None
			else {
				"subject": clean_subject,
				"description": clean_description,
			}
		)

		def perform_create() -> dict[str, object]:
			locale_profile = self._locale_reader.read_customer_locale(scope.user)
			opened_moment = self._clock.now()
			routing_decision = self._queue_router.route(locale_profile, opened_at=opened_moment)
			created_ticket = self._helpdesk_gateway.create_ticket(
				scope=scope,
				subject=clean_subject,
				description=clean_description,
				customer_language=locale_profile.language,
				customer_time_zone=locale_profile.time_zone,
				support_queue=routing_decision.queue,
				helpdesk_team=routing_decision.helpdesk_team,
			)
			return created_ticket.to_dict()

		created_response = self._idempotency_service.execute(
			organization=scope.site,
			account=scope.user,
			operation="platform_core.api.support.create_ticket",
			key=idempotency_key,
			payload=effective_payload,
			action=perform_create,
		)
		return dict(created_response)  # type: ignore[arg-type]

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

	@staticmethod
	def _page_number(raw_number: object, *, minimum: int, maximum: int | None = None) -> int:
		if isinstance(raw_number, bool):
			_reject_validation("Enter a valid ticket page.")
		if isinstance(raw_number, str) and raw_number.strip().isdigit():
			raw_number = int(raw_number.strip(), 10)
		if (
			not isinstance(raw_number, int)
			or raw_number < minimum
			or (maximum is not None and raw_number > maximum)
		):
			_reject_validation("Enter a valid ticket page.")
		return raw_number

	def list_tickets(
		self,
		*,
		start: object = 0,
		page_length: object = DEFAULT_TICKET_PAGE_LENGTH,
	) -> dict[str, object]:
		"""Return one page of the caller's readable company tickets on this site, newest first."""
		scope = self._scope_gateway.require_scope()
		if not bool(frappe.has_permission(TICKET_DOCTYPE, "read", user=scope.user)):
			_deny_access()
		first_row = self._page_number(start, minimum=0)
		row_count = self._page_number(page_length, minimum=1, maximum=MAX_TICKET_PAGE_LENGTH)
		# Read one extra row to tell the caller whether another page exists.
		records = self._helpdesk_gateway.list_tickets(scope=scope, start=first_row, limit=row_count + 1)
		owned = [
			record
			for record in records
			if record.company == scope.company and normalize_site_name(record.site) == scope.site
		]
		return {
			"tickets": [record.to_summary_dict() for record in owned[:row_count]],
			"start": first_row,
			"page_length": row_count,
			"has_more": len(records) > row_count,
		}

	def get_ticket(self, *, ticket: str) -> dict[str, object]:
		"""Return the owned company ticket with its customer and team messages."""
		_scope, ticket_record = self._require_owned_ticket(ticket)
		messages = self._helpdesk_gateway.list_messages(ticket_record.name)
		return {**ticket_record.to_dict(), "messages": [message.to_dict() for message in messages]}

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
		locale_reader=FrappeCustomerLocaleReader(),
		queue_router=SupportQueueRouter(
			config_source=FileSupportQueueConfigLoader(),
			language_directory=ContractOpenLanguageDirectory(),
		),
		clock=SystemSupportClock(),
	)
