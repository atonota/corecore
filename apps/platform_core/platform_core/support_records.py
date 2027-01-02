# SPDX-License-Identifier: MIT
"""Support errors, scope and ticket records, and adapter protocols (CC-P234, CC-P495).

Split out of `platform_core.customer_support`, which re-exports every public name.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn, Protocol

import frappe

from platform_core.support_queue_config import (
	HELPDESK_APP,
	MAX_TICKET_ID_LENGTH,
	TICKET_DOCTYPE,
	TRANSLATION_CONTEXT,
	CustomerLocaleProfile,
	SupportQueueConfig,
)


def _translate(message: str) -> str:
	return frappe._(message, context=TRANSLATION_CONTEXT)


def _deny_access(message: str = "Not permitted.") -> NoReturn:
	frappe.throw(_translate(message), frappe.PermissionError)


def _reject_validation(message: str) -> NoReturn:
	frappe.throw(_translate(message), frappe.ValidationError)


class SupportUnavailableError(frappe.ValidationError):
	"""Raised when the separate Helpdesk app is not installed on the tenant site (HTTP 503)."""

	http_status_code = 503


def require_helpdesk_installed() -> None:
	"""Stop a support request with `SupportUnavailableError` when Helpdesk is not installed."""
	# A site that only carries the `HD Ticket` DocType (for example a migrated copy) keeps working.
	if not frappe.db.exists("DocType", TICKET_DOCTYPE) and HELPDESK_APP not in frappe.get_installed_apps():
		frappe.throw(
			_translate("Helpdesk is not installed on this site. Support tickets are unavailable."),
			SupportUnavailableError,
		)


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
	raised_by: str = ""
	customer_language: str = ""
	customer_time_zone: str = ""
	support_queue: str = ""
	app_version: str = ""

	def to_dict(self) -> dict[str, object]:
		return {
			"name": self.name,
			"subject": self.subject,
			"description": self.description,
			"status": self.status,
			"company": self.company,
			"site": self.site,
			"raised_by": self.raised_by,
			"customer_language": self.customer_language,
			"customer_time_zone": self.customer_time_zone,
			"support_queue": self.support_queue,
			"app_version": self.app_version,
			"version": self.modified,
		}

	def to_summary_dict(self) -> dict[str, object]:
		"""List row without the ticket body; `get_ticket` returns the full ticket."""
		return {
			"name": self.name,
			"subject": self.subject,
			"status": self.status,
			"company": self.company,
			"site": self.site,
			"raised_by": self.raised_by,
			"app_version": self.app_version,
			"version": self.modified,
		}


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


@dataclass(frozen=True, slots=True)
class SupportMessageRecord:
	"""Public message of a Helpdesk ticket conversation; internal comments are never included."""

	name: str
	author_role: str
	content: str
	sent_at: str

	def to_dict(self) -> dict[str, object]:
		return {
			"name": self.name,
			"author_role": self.author_role,
			"content": self.content,
			"sent_at": self.sent_at,
		}


class SupportScopeGateway(Protocol):
	"""Server-side company, site, membership and ticket permission collaborator."""

	def require_scope(self) -> TenantSupportScope:
		"""Verify active site, company membership and Helpdesk availability."""

	def require_create_scope(self) -> TenantSupportScope:
		"""Verify active scope plus create permission on `HD Ticket`."""

	def require_ticket_access(self, ticket_name: str) -> TenantSupportScope:
		"""Verify active scope plus read and write permission on `ticket_name`."""


class CustomerLocaleReader(Protocol):
	"""Collaborator reading a customer's language and time zone from user settings."""

	def read_customer_locale(self, user: str) -> CustomerLocaleProfile:
		"""Resolve the BCP 47 language tag and IANA time zone of `user`."""


class OpenLanguageDirectory(Protocol):
	"""Collaborator returning the set of open base language codes."""

	def open_languages(self) -> frozenset[str]:
		"""Return lowercase ISO 639 codes of currently open product languages."""


class SupportQueueConfigSource(Protocol):
	"""Collaborator loading the site's support queue routing configuration."""

	def load_config(self) -> SupportQueueConfig:
		"""Return validated follow-the-sun support queue rules."""


class SupportClock(Protocol):
	"""Clock collaborator providing the current UTC instant for working-hours checks."""

	def now(self) -> datetime:
		"""Return the current timezone-aware datetime."""


class HelpdeskTicketGateway(Protocol):
	"""Helpdesk persistence collaborator injected into `CustomerSupportService`."""

	def create_ticket(
		self,
		*,
		scope: TenantSupportScope,
		subject: str,
		description: str,
		customer_language: str,
		customer_time_zone: str,
		support_queue: str,
		helpdesk_team: str = "",
	) -> SupportTicketRecord:
		"""Persist a new company support ticket with customer locale, routed queue and its Helpdesk team."""

	def read_ticket(self, ticket_name: str) -> SupportTicketRecord | None:
		"""Return ticket metadata for `ticket_name`, or `None` when absent."""

	def list_tickets(
		self,
		*,
		scope: TenantSupportScope,
		start: int,
		limit: int,
	) -> tuple[SupportTicketRecord, ...]:
		"""Return up to `limit` readable tickets of `scope`'s company and site, newest first."""

	def list_messages(self, ticket_name: str) -> tuple[SupportMessageRecord, ...]:
		"""Return the customer and team messages of `ticket_name` in time order."""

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
