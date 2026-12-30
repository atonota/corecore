# SPDX-License-Identifier: MIT
"""HTTP entry point for electronic signature verification of stored files (CC-P320).

Contract: `contracts/platform_core-signature-verification.openapi.yaml`.
The provider interface and fake verifier live in `platform_core.signature_verification`.
"""

from __future__ import annotations

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.signature_verification import (
	FILE_DOCTYPE,
	MAX_FILE_ID_LENGTH,
	TRANSLATION_CONTEXT,
	SignatureVerificationError,
	default_signature_verification_service,
)


def _mark_private_response() -> None:
	local_ctx = getattr(frappe, "local", None)
	headers = getattr(local_ctx, "response_headers", None)
	if isinstance(headers, dict):
		headers["Cache-Control"] = "private, no-store"


def _clean_file_id(raw_file: object) -> str:
	if not isinstance(raw_file, str):
		frappe.throw(
			frappe._("Enter the file record to verify.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)
	cleaned = raw_file.strip()
	if not cleaned or len(cleaned) > MAX_FILE_ID_LENGTH or any(ord(ch) < 32 for ch in cleaned):
		frappe.throw(
			frappe._("Enter the file record to verify.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)
	return cleaned


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def verify_file_signature(file: object = None) -> dict[str, object]:
	"""Verify the electronic signature of a stored `File` record the caller may read."""
	session = getattr(frappe, "session", None)
	user = getattr(session, "user", None)
	if not isinstance(user, str) or not user or user == "Guest":
		frappe.throw(
			frappe._("No permission to verify this file.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	_mark_private_response()
	cleaned_file = _clean_file_id(file)
	try:
		file_doc = frappe.get_doc(FILE_DOCTYPE, cleaned_file)
	except frappe.DoesNotExistError:
		clear = getattr(frappe, "clear_last_message", None)
		if callable(clear):
			clear()
		frappe.throw(
			frappe._("No permission to verify this file.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	if not frappe.has_permission(FILE_DOCTYPE, "read", doc=file_doc, user=user):
		frappe.throw(
			frappe._("No permission to verify this file.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	try:
		verified = default_signature_verification_service().verify_file(cleaned_file, user=user)
	except SignatureVerificationError as verification_error:
		frappe.throw(str(verification_error), frappe.ValidationError)
	return verified.to_dict()
