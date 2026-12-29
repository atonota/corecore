# SPDX-License-Identifier: MIT
"""Submit or cancel one document at the version the member opened (CC-P380).

Submitting turns a draft (`docstatus` 0) into an unchangeable official record (`docstatus` 1).
Cancelling turns a submitted record into a cancelled one (`docstatus` 2). Both run Frappe's own
`Document.submit` and `Document.cancel`, so the ledger and stock logic of the owning app
(for example ERPNext invoices and journal entries) runs unchanged.

The server locks the record, checks the `submit` or `cancel` right of the member on this record
(company user permissions included), then compares the version the form read
(`contracts/idempotency.md`, section 7). A stale version changes nothing and answers 409.
The member and the time are written to the record (`modified_by`, `modified`) and to a timeline
comment. Bulk submission is out of scope.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import frappe

from platform_core.shell.error_response import ErrorResponseService, error_response_service
from platform_core.shell.record_edit import MAX_NAME_LENGTH, MAX_VERSION_LENGTH, invalid, short_text
from platform_core.version_check import check_version, effective_record_version

CONTEXT = "shell.document_status"
DRAFT = 0
SUBMITTED = 1
CANCELLED = 2


@dataclass(frozen=True, slots=True)
class StatusChange:
	"""One allowed `docstatus` move and the Frappe method that performs it."""

	operation: str
	permission: str
	from_status: int
	to_status: int
	method: str
	comment_type: str
	comment_text: str


SUBMIT = StatusChange(
	operation="collection.submit_record",
	permission="submit",
	from_status=DRAFT,
	to_status=SUBMITTED,
	method="submit",
	comment_type="Submitted",
	comment_text="{0} submitted this document at {1}.",
)
CANCEL = StatusChange(
	operation="collection.cancel_record",
	permission="cancel",
	from_status=SUBMITTED,
	to_status=CANCELLED,
	method="cancel",
	comment_type="Cancelled",
	comment_text="{0} cancelled this document at {1}.",
)


@dataclass(frozen=True, slots=True)
class StatusRequest:
	doctype: str
	name: str
	version: str


class DocumentStatusService:
	"""Constructor-injected service behind the panel submit and cancel endpoints."""

	def __init__(
		self,
		*,
		form_reader: Callable[[], Any] | None = None,
		error_service: ErrorResponseService | None = None,
	) -> None:
		self._form_reader = form_reader
		self._error_service = error_service

	def submit(self, user: str) -> dict[str, Any]:
		return self._run(SUBMIT, user)

	def cancel(self, user: str) -> dict[str, Any]:
		return self._run(CANCEL, user)

	def _read(self) -> StatusRequest:
		form = frappe.form_dict if self._form_reader is None else self._form_reader()
		if not hasattr(form, "get"):
			invalid()
		return StatusRequest(
			doctype=short_text(form.get("doctype"), MAX_NAME_LENGTH),
			name=short_text(form.get("name"), MAX_NAME_LENGTH),
			version=short_text(form.get("version"), MAX_VERSION_LENGTH),
		)

	def _run(self, change: StatusChange, user: str) -> dict[str, Any]:
		service = error_response_service() if self._error_service is None else self._error_service
		return service.run(change.operation, lambda: self._change(change, user))

	def _change(self, change: StatusChange, user: str) -> dict[str, Any]:
		request = self._read()
		meta = frappe.get_meta(request.doctype)
		if meta.istable:
			invalid()
		try:
			doc = frappe.get_doc(request.doctype, request.name, for_update=True)
			doc.check_permission(change.permission)
		except frappe.PermissionError:
			# The detailed permission message may identify another company.
			frappe.clear_messages()
			frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
		# Frappe grants no `submit` right on a DocType that cannot be submitted. The permission is
		# checked first, so a member without the right always gets the same 403 answer.
		if not meta.is_submittable:
			invalid()
		check_version(
			doc,
			request.version,
			frappe._(
				"Another member changed this document after you opened it. Open the latest version and try again.",
				context=CONTEXT,
			),
		)
		if doc.docstatus != change.from_status:
			invalid()
		try:
			getattr(doc, change.method)()
		except frappe.PermissionError:
			frappe.clear_messages()
			frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
		changed_by = str(getattr(doc, "modified_by", None) or user)
		changed_at = str(doc.modified)
		doc.add_comment(
			change.comment_type,
			text=frappe._(change.comment_text, context=CONTEXT).format(changed_by, changed_at),
			comment_email=changed_by,
		)
		return {
			"name": doc.name,
			"version": effective_record_version(doc),
			"docstatus": int(doc.docstatus),
			"changed_by": changed_by,
			"changed_at": changed_at,
		}


def submit_record(user: str) -> dict[str, Any]:
	"""Submit one draft document at the version the member opened."""
	return DocumentStatusService().submit(user)


def cancel_record(user: str) -> dict[str, Any]:
	"""Cancel one submitted document at the version the member opened."""
	return DocumentStatusService().cancel(user)
