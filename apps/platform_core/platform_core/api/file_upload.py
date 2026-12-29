# SPDX-License-Identifier: MIT
"""HTTP entry points for resumable chunked file uploads (CC-195).

The business rules and company-site isolation live in `platform_core.access.files`.
Contract: `contracts/platform_core-access.openapi.yaml`.
"""

from __future__ import annotations

import base64
import binascii

import frappe

from platform_core.access import files
from platform_core.company_rate_limit import company_rate_limit

TRANSLATION_CONTEXT = "platform_core.access"

# CC-P199: company limits per 60 seconds. All users of one company share them.
# The limit runs before the endpoint, so a refused request writes no chunk and no file.
COMPANY_WINDOW_SECONDS = 60
START_COMPANY_LIMIT = 120
CHUNK_COMPANY_LIMIT = 2400
STATUS_COMPANY_LIMIT = 600
COMPLETE_COMPANY_LIMIT = 120


def _mark_private_response() -> None:
	headers = getattr(frappe.local, "response_headers", None)
	if isinstance(headers, dict):
		headers["Cache-Control"] = "private, no-store"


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


def _parse_private_flag(raw_flag: object) -> bool:
	if isinstance(raw_flag, bool):
		return raw_flag
	parsed = _parse_int(raw_flag)
	if parsed not in (0, 1):
		frappe.throw(
			frappe._("Expected an integer field.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)
	return bool(parsed)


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
@company_rate_limit(limit=START_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def start_file_upload(
	file_name: str,
	chunk_count: int,
	total_size: int,
	is_private: int | bool = 1,
	attached_to_doctype: str | None = None,
	attached_to_name: str | None = None,
) -> dict[str, object]:
	"""Open a resumable chunked upload bound to the active company site, user and target record."""
	user = frappe.session.user
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("No permission to upload files.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	_mark_private_response()
	progress = files.default_resumable_upload_service().start_upload(
		file_name=file_name,
		chunk_count=_parse_int(chunk_count),
		total_size=_parse_int(total_size),
		is_private=_parse_private_flag(is_private),
		attached_to_doctype=attached_to_doctype,
		attached_to_name=attached_to_name,
	)
	return progress.to_dict()


@frappe.whitelist(methods=["POST"])
@company_rate_limit(limit=CHUNK_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def upload_file_chunk(
	upload_id: str,
	chunk_index: int,
	content: str | None = None,
) -> dict[str, object]:
	"""Store one chunk bound to `upload_id` after verifying company site, owner and record access."""
	user = frappe.session.user
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("No permission to upload files.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	_mark_private_response()
	chunk_bytes = _read_chunk_bytes(content)
	progress = files.default_resumable_upload_service().store_chunk(
		upload_id=upload_id,
		chunk_index=_parse_int(chunk_index),
		content=chunk_bytes,
	)
	return progress.to_dict()


@frappe.whitelist(methods=["GET"])
@company_rate_limit(limit=STATUS_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def get_file_upload_status(upload_id: str) -> dict[str, object]:
	"""Return received and missing chunk indices for `upload_id`."""
	user = frappe.session.user
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("No permission to upload files.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	_mark_private_response()
	progress = files.default_resumable_upload_service().upload_status(upload_id=upload_id)
	return progress.to_dict()


@frappe.whitelist(methods=["POST"])
@company_rate_limit(limit=COMPLETE_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def complete_file_upload(upload_id: str) -> dict[str, object]:
	"""Assemble all chunks in index order, verify file content and save the target File record."""
	user = frappe.session.user
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("No permission to upload files.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	_mark_private_response()
	completed = files.default_resumable_upload_service().complete_upload(upload_id=upload_id)
	return completed.to_dict()


@frappe.whitelist(methods=["POST"])
def purge_expired_file_uploads() -> dict[str, object]:
	"""Remove expired upload sessions of the active company site and their chunks (System Manager only).

	The service refuses every caller without the "System Manager" role before it reads any upload.
	"""
	user = frappe.session.user
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(
			frappe._("No permission to remove expired uploads.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	purged = files.default_resumable_upload_service().purge_expired_uploads()
	return purged.to_dict()
