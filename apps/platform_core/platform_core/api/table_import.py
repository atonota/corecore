# SPDX-License-Identifier: MIT
"""Table import endpoints. The business rule is in `platform_core.shell.table_import` (CC-193, CC-P331).

Contract: `contracts/platform_core-table-import.openapi.yaml`.
"""

import frappe
from frappe import _

from platform_core.company_rate_limit import company_rate_limit
from platform_core.shell import table_import

# CC-P199: all users of one company share 60 previews per 60 seconds.
PREVIEW_COMPANY_LIMIT = 60
COMPANY_WINDOW_SECONDS = 60


@frappe.whitelist(methods=["POST"])
@company_rate_limit(limit=PREVIEW_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def preview_table(
	doctype: str,
	content: str | None = None,
	content_base64: str | None = None,
	encoding: str | None = None,
) -> dict:
	"""Checks a table file against the fields of a document type (CC-193). Writes no record.

	The caller sends the text (`content`) or the file bytes in base64 (`content_base64`, CC-P331).
	For bytes the server detects the encoding, or uses `encoding` when the user chose one.
	The caller needs the create permission on the document type. Errors carry the data row number.
	"""
	user = frappe.session.user
	if not doctype or not frappe.db.exists("DocType", doctype):
		frappe.throw(_("No permission to import this document type."), frappe.PermissionError)
	if not frappe.has_permission(doctype, "create", user=user):
		frappe.throw(_("No permission to import this document type."), frappe.PermissionError)
	return table_import.preview_table(
		doctype, content, user, content_base64=content_base64, encoding=encoding
	)
