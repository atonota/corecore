# SPDX-License-Identifier: MIT
"""HTTP entry points for customer support tickets: create, list, read, reply, attach, edit and SLA escalation.

Tasks: CC-P233, CC-P234, CC-P315, CC-P385, CC-P386, SA-30.

Domain rules, tenant scoping, chunked upload verification and version checks live in
`platform_core.customer_support`. Contract: `contracts/platform_core-support.openapi.yaml`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Sequence

import frappe

from platform_core import customer_support, support_escalation
from platform_core.idempotency import write_guard

TICKET_DOCTYPE = customer_support.TICKET_DOCTYPE
TRANSLATION_CONTEXT = customer_support.TRANSLATION_CONTEXT


def customer_support_service() -> customer_support.CustomerSupportService:
	"""Return the production `CustomerSupportService` for the active tenant site."""
	return customer_support.default_customer_support_service()


def support_escalation_service() -> support_escalation.SupportEscalationService:
	"""Return the production `SupportEscalationService` for the active tenant site."""
	return support_escalation.default_support_escalation_service()


def _mark_private_response() -> None:
	headers = getattr(frappe.local, "response_headers", None)
	if isinstance(headers, dict):
		headers["Cache-Control"] = "private, no-store"


def _require_authenticated_user() -> str:
	session = getattr(frappe.local, "session", None)
	raw_user = (
		getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
	)
	user = str(raw_user or "").strip()
	if not user or user == "Guest":
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	# CC-P385: a site without the separate Helpdesk app answers with a clear HTTP 503 error.
	customer_support.require_helpdesk_installed()
	return user


def _parse_int(raw_number: object) -> int:
	if isinstance(raw_number, bool):
		frappe.throw(
			frappe._("Expected an integer field.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)
	if isinstance(raw_number, int):
		return raw_number
	if isinstance(raw_number, str) and raw_number.strip().lstrip("-").isdigit():
		try:
			return int(raw_number.strip(), 10)
		except ValueError:
			pass
	frappe.throw(
		frappe._("Expected an integer field.", context=TRANSLATION_CONTEXT),
		frappe.ValidationError,
	)


def _parse_optional_int(raw_number: object) -> int | None:
	if raw_number is None or raw_number == "":
		return None
	return _parse_int(raw_number)


def _read_chunk_bytes(encoded_content: str | None) -> bytes:
	request = getattr(frappe.local, "request", None) or getattr(frappe, "request", None)
	uploaded_files = getattr(request, "files", None) if request is not None else None
	if uploaded_files and "file" in uploaded_files:
		stream = getattr(uploaded_files["file"], "stream", None)
		if stream is not None:
			return bytes(stream.read())
	if isinstance(encoded_content, str) and encoded_content:
		try:
			return base64.b64decode(encoded_content, validate=True)
		except (ValueError, binascii.Error):
			frappe.throw(
				frappe._(
					"Expected base64 chunk content or an uploaded chunk file.",
					context=TRANSLATION_CONTEXT,
				),
				frappe.ValidationError,
			)
	frappe.throw(
		frappe._(
			"Expected base64 chunk content or an uploaded chunk file.",
			context=TRANSLATION_CONTEXT,
		),
		frappe.ValidationError,
	)


@frappe.whitelist(methods=["POST"])
def create_ticket(
	subject: str,
	description: str,
) -> dict[str, object]:
	"""Open an idempotent company support ticket carrying customer locale and follow-the-sun queue."""
	user = _require_authenticated_user()
	if not frappe.has_permission(TICKET_DOCTYPE, "create", user=user):
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	payload = write_guard.merged_request_payload(
		{
			"subject": subject,
			"description": description,
		}
	)
	return customer_support_service().create_ticket(
		subject=subject,
		description=description,
		idempotency_key=write_guard.read_idempotency_header(),
		request_payload=payload,
	)


@frappe.whitelist(methods=["GET"])
def list_tickets(
	start: int = 0,
	page_length: int = customer_support.DEFAULT_TICKET_PAGE_LENGTH,
) -> dict[str, object]:
	"""Return one page of the caller's company support tickets on this site, newest first (CC-P233)."""
	user = _require_authenticated_user()
	if not frappe.has_permission(TICKET_DOCTYPE, "read", user=user):
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	return customer_support_service().list_tickets(start=start, page_length=page_length)


@frappe.whitelist(methods=["GET"])
def get_ticket(ticket: str) -> dict[str, object]:
	"""Return the caller's company support ticket with the customer and support team messages."""
	user = _require_authenticated_user()
	target_doc = ticket.strip() if isinstance(ticket, str) and ticket.strip() else None
	if not frappe.has_permission(TICKET_DOCTYPE, "read", doc=target_doc, user=user):
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	return customer_support_service().get_ticket(ticket=ticket)


@frappe.whitelist(methods=["POST"])
def add_reply(
	ticket: str,
	message: str,
	attachments: Sequence[str] | str | None = None,
) -> dict[str, object]:
	"""Add an idempotent customer reply to a company support ticket."""
	user = _require_authenticated_user()
	target_doc = ticket.strip() if isinstance(ticket, str) and ticket.strip() else None
	if not frappe.has_permission(TICKET_DOCTYPE, "write", doc=target_doc, user=user):
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	payload = write_guard.merged_request_payload(
		{
			"ticket": ticket,
			"message": message,
			"attachments": attachments,
		}
	)
	return customer_support_service().add_reply(
		ticket=ticket,
		message=message,
		attachments=attachments,
		idempotency_key=write_guard.read_idempotency_header(),
		request_payload=payload,
	)


@frappe.whitelist(methods=["POST"])
def upload_attachment_chunk(
	ticket: str,
	file_name: str | None = None,
	chunk_index: int = 0,
	chunk_count: int | None = None,
	total_size: int | None = None,
	upload_id: str | None = None,
	file_key: str | None = None,
	content: str | None = None,
) -> dict[str, object]:
	"""Store one private attachment chunk for a company support ticket and verify assembled bytes."""
	user = _require_authenticated_user()
	target_doc = ticket.strip() if isinstance(ticket, str) and ticket.strip() else None
	if not frappe.has_permission(TICKET_DOCTYPE, "write", doc=target_doc, user=user):
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	parsed_index = _parse_int(chunk_index)
	parsed_count = _parse_optional_int(chunk_count)
	parsed_total = _parse_optional_int(total_size)
	chunk_bytes = _read_chunk_bytes(content)
	payload = write_guard.merged_request_payload(
		{
			"ticket": ticket,
			"file_name": file_name,
			"chunk_index": parsed_index,
			"chunk_count": parsed_count,
			"total_size": parsed_total,
			"upload_id": upload_id,
			"file_key": file_key,
			"chunk_sha256": hashlib.sha256(chunk_bytes).hexdigest(),
		}
	)
	payload.pop("content", None)
	return customer_support_service().upload_attachment_chunk(
		ticket=ticket,
		chunk_bytes=chunk_bytes,
		chunk_index=parsed_index,
		chunk_count=parsed_count,
		total_size=parsed_total,
		file_name=file_name,
		upload_id=upload_id,
		file_key=file_key,
		idempotency_key=write_guard.read_idempotency_header(),
		request_payload=payload,
	)


@frappe.whitelist(methods=["POST"])
def update_ticket(
	ticket: str,
	version: str,
	subject: str | None = None,
	description: str | None = None,
	status: str | None = None,
) -> dict[str, str]:
	"""Edit a company support ticket only when `version` matches its current modified timestamp."""
	user = _require_authenticated_user()
	target_doc = ticket.strip() if isinstance(ticket, str) and ticket.strip() else None
	if not frappe.has_permission(TICKET_DOCTYPE, "write", doc=target_doc, user=user):
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	return customer_support_service().update_ticket(
		ticket=ticket,
		version=version,
		subject=subject,
		description=description,
		status=status,
	)


@frappe.whitelist(methods=["POST"])
def escalate_overdue_tickets() -> dict[str, object]:
	"""Escalate each open ticket past its Helpdesk SLA time once to its escalation contact (CC-P386)."""
	user = _require_authenticated_user()
	support_escalation.require_escalation_role(user)
	# The check assigns tickets, so the caller must also be able to write Helpdesk tickets.
	if not frappe.has_permission(TICKET_DOCTYPE, "write", user=user):
		frappe.throw(
			frappe._("Not permitted.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	return support_escalation_service().run()
