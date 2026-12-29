# SPDX-License-Identifier: MIT
"""Bulk table import and failed-row retry endpoints (CC-P201).

Validates the uploaded table text with `platform_core.shell.table_import.preview_table` and executes
row writes through `platform_core.idempotency.bulk`. Company running limits are checked from
`PLT Bulk Job` records through constructor-injected collaborators.

Contract: `contracts/platform_core-table-import.openapi.yaml` and `contracts/idempotency.md`.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

import frappe
from frappe import _
from frappe.model.document import Document

from platform_core.idempotency import bulk
from platform_core.idempotency.company_queue import WAITING, CompanyJobQueue
from platform_core.idempotency.core import (
	REPLAYED_HEADER,
	default_organization,
	key_name,
	request_key,
)
from platform_core.shell import table_import

START_ENDPOINT = "platform_core.api.bulk.start_import"
RETRY_ENDPOINT = "platform_core.api.bulk.retry_failed_rows"


def _mark_replayed() -> None:
	headers = getattr(frappe.local, "response_headers", None)
	if isinstance(headers, dict):
		headers[REPLAYED_HEADER] = "true"


def _create_document(doctype: str, fields: dict[str, object]) -> Document:
	prepared = {
		field_name: float(cell_val) if isinstance(cell_val, Decimal) else cell_val
		for field_name, cell_val in fields.items()
		if cell_val is not None
	}
	record = frappe.get_doc({"doctype": doctype, **prepared})
	record.insert()
	return record


class BulkImportService:
	"""Coordinates table validation, company slot limits, and idempotent bulk row execution."""

	def __init__(
		self,
		*,
		preview_table: Callable[[str, str, str], dict],
		queue: CompanyJobQueue,
		record_creator: Callable[[str, dict[str, object]], Document],
	) -> None:
		self._preview_table = preview_table
		self._queue = queue
		self._record_creator = record_creator

	def start_import(
		self,
		*,
		doctype: str,
		content: str,
		organization: str,
		account: str,
		key: str | None,
	) -> dict:
		scope = bulk.checked_scope(
			endpoint=START_ENDPOINT,
			key=key,
			organization=organization,
			account=account,
		)
		keyed_rows = self._validated_rows(
			doctype=doctype,
			content=content,
			account=account,
			job_key=scope["key"],
		)
		existing = bulk.inspect_job(rows=keyed_rows, **scope)
		if existing is not None:
			if existing["status"] in (bulk.DONE, bulk.PARTIAL):
				_mark_replayed()
				return self._render_job(doctype=doctype, keyed_rows=keyed_rows, **scope)
			if existing["status"] == WAITING and not self._queue.can_start(organization):
				_mark_replayed()
				return self._render_job(doctype=doctype, keyed_rows=keyed_rows, **scope)

		if not self._queue.can_start(organization):
			waiting_state = bulk.queue_waiting_job(rows=keyed_rows, **scope)
			return self._render_job(
				doctype=doctype,
				keyed_rows=keyed_rows,
				state=waiting_state,
				**scope,
			)

		final_state = bulk.run_bulk_job(
			rows=keyed_rows,
			process_row=lambda row: self._record_creator(doctype, row["values"]),
			**scope,
		)
		return self._render_job(doctype=doctype, keyed_rows=keyed_rows, state=final_state, **scope)

	def retry_failed_rows(
		self,
		*,
		doctype: str,
		content: str,
		organization: str,
		account: str,
		key: str | None,
		job_key: str | None = None,
	) -> dict:
		bulk.checked_scope(
			endpoint=RETRY_ENDPOINT,
			key=key,
			organization=organization,
			account=account,
		)
		target_key = key if job_key is None else job_key
		scope = bulk.checked_scope(
			endpoint=START_ENDPOINT,
			key=target_key,
			organization=organization,
			account=account,
		)
		keyed_rows = self._validated_rows(
			doctype=doctype,
			content=content,
			account=account,
			job_key=scope["key"],
		)
		existing = bulk.inspect_job(rows=keyed_rows, **scope)
		if existing is None:
			frappe.throw(_("Not found"), frappe.DoesNotExistError)

		current_state = bulk.job_status(**scope)
		if not current_state["failed_row_keys"]:
			_mark_replayed()
			return self._render_job(
				doctype=doctype,
				keyed_rows=keyed_rows,
				state=current_state,
				**scope,
			)

		if not self._queue.can_start(organization):
			waiting_state = bulk.queue_waiting_job(rows=keyed_rows, **scope)
			return self._render_job(
				doctype=doctype,
				keyed_rows=keyed_rows,
				state=waiting_state,
				**scope,
			)

		retried_state = bulk.run_bulk_job(
			rows=keyed_rows,
			process_row=lambda row: self._record_creator(doctype, row["values"]),
			failed_only=True,
			**scope,
		)
		return self._render_job(doctype=doctype, keyed_rows=keyed_rows, state=retried_state, **scope)

	def _validated_rows(
		self,
		*,
		doctype: str,
		content: str,
		account: str,
		job_key: str,
	) -> list[dict]:
		preview = self._preview_table(doctype, content, account)
		if not preview["valid"]:
			first_message = preview["errors"][0]["message"]
			frappe.throw(first_message, frappe.ValidationError)
		if not preview["rows"]:
			frappe.throw(_("The table file has no data rows."), frappe.ValidationError)
		return [
			{
				"row_key": f"{job_key}:{checked_row['row']}",
				"row": checked_row["row"],
				"doctype": doctype,
				"values": checked_row["values"],
			}
			for checked_row in preview["rows"]
		]

	@staticmethod
	def _render_job(
		*,
		doctype: str,
		keyed_rows: list[dict],
		endpoint: str,
		key: str,
		organization: str,
		account: str,
		state: dict | None = None,
	) -> dict:
		scope = {
			"endpoint": endpoint,
			"key": key,
			"organization": organization,
			"account": account,
		}
		current = state if state is not None else bulk.job_status(**scope)
		row_numbers = {entry["row_key"]: entry["row"] for entry in keyed_rows}
		stored_rows = [
			{
				"row": row_numbers[stored["row_key"]],
				"row_key": stored["row_key"],
				"status": stored["status"],
				"result_doctype": stored["result_doctype"],
				"result_name": stored["result_name"],
			}
			for stored in bulk.row_results(**scope)
			if stored["row_key"] in row_numbers
		]
		stored_rows.sort(key=lambda entry: entry["row"])
		return {
			"job": key_name(**scope),
			"doctype": doctype,
			"status": current["status"],
			"total_rows": current["total_rows"],
			"succeeded_rows": current["succeeded_rows"],
			"failed_rows": current["failed_rows"],
			"failed_row_keys": current["failed_row_keys"],
			"rows": stored_rows,
		}


def site_bulk_import_service() -> BulkImportService:
	"""Construct `BulkImportService` with site collaborators for the active request."""
	return BulkImportService(
		preview_table=table_import.preview_table,
		queue=bulk.job_queue(START_ENDPOINT),
		record_creator=_create_document,
	)


@frappe.whitelist(methods=["POST"])
def start_import(doctype: str, content: str) -> dict:
	"""Validate a table file and import its rows as an idempotent bulk job (CC-P201).

	The caller needs the create permission on the target document type.
	"""
	user = frappe.session.user
	if not doctype or not frappe.db.exists("DocType", doctype):
		frappe.throw(_("No permission to import this document type."), frappe.PermissionError)
	if not frappe.has_permission(doctype, "create", user=user):
		frappe.throw(_("No permission to import this document type."), frappe.PermissionError)
	return site_bulk_import_service().start_import(
		doctype=doctype,
		content=content,
		organization=default_organization(),
		account=user,
		key=request_key(),
	)


@frappe.whitelist(methods=["POST"])
def retry_failed_rows(doctype: str, content: str, job_key: str | None = None) -> dict:
	"""Retry only the failed rows of an existing bulk table import job (CC-P201).

	The caller needs the create permission on the target document type.
	"""
	user = frappe.session.user
	if not doctype or not frappe.db.exists("DocType", doctype):
		frappe.throw(_("No permission to import this document type."), frappe.PermissionError)
	if not frappe.has_permission(doctype, "create", user=user):
		frappe.throw(_("No permission to import this document type."), frappe.PermissionError)
	return site_bulk_import_service().retry_failed_rows(
		doctype=doctype,
		content=content,
		organization=default_organization(),
		account=user,
		key=request_key(),
		job_key=job_key,
	)
