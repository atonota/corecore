# SPDX-License-Identifier: MIT
"""HTTP entry point for scanned panel uploads (CC-P354).

A panel account sends one file. The file waits in quarantine until the virus scanner answers.
Only a clean file is saved. The rules live in `platform_core.access.upload_scan`.
Contract: `contracts/platform_core-access.openapi.yaml`.
"""

from __future__ import annotations

import frappe

from platform_core.access import upload_scan

TRANSLATION_CONTEXT = "platform_core.access"


def _uploaded_file():
	request = getattr(frappe.local, "request", None) or getattr(frappe, "request", None)
	uploaded_files = getattr(request, "files", None) if request is not None else None
	if not uploaded_files or "file" not in uploaded_files:
		frappe.throw(
			frappe._("Attach one file in the file field.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)
	return uploaded_files["file"]


def _private_flag(raw_flag: object) -> bool:
	if raw_flag in (1, "1", True):
		return True
	if raw_flag in (0, "0", False):
		return False
	frappe.throw(
		frappe._("Expected an integer field.", context=TRANSLATION_CONTEXT),
		frappe.ValidationError,
	)


@frappe.whitelist(methods=["POST"])
def upload_scanned_file(
	is_private: int | str = 1,
	attached_to_doctype: str | None = None,
	attached_to_name: str | None = None,
) -> dict[str, object]:
	"""Save the uploaded file only after the virus scanner reports it clean."""
	if not frappe.has_permission("File", "create"):
		frappe.throw(
			frappe._("No permission to upload files.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	headers = getattr(frappe.local, "response_headers", None)
	if isinstance(headers, dict):
		headers["Cache-Control"] = "private, no-store"
	uploaded = _uploaded_file()
	content = bytes(uploaded.stream.read())
	completed = upload_scan.default_scanned_upload_service().upload(
		file_name=uploaded.filename or "",
		content=content,
		is_private=_private_flag(is_private),
		attached_to_doctype=attached_to_doctype,
		attached_to_name=attached_to_name,
	)
	return completed.to_dict()
