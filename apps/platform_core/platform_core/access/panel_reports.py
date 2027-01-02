# SPDX-License-Identifier: MIT
"""CC-P246: the panel runs a report and downloads the PDF of a record (G-72).

The panel user is a Website User. Frappe's own `frappe.desk.query_report.run` and
`frappe.utils.print_format.download_pdf` are not on the panel allow list, so the panel calls the
two endpoints in `platform_core.api.reports`. This module holds their services.

Report run:

1. The user needs the Report record's role (`Report.is_permitted`) and the "report" right of the
   report's document type.
2. The report gate of the access engine (`reports.guard`) decides before any data is read. The
   same gate runs again inside `GuardedReport.execute_query_report` and
   `GuardedReport.execute_script_report` when Frappe executes the report.
3. A report marked "Prepared Report" in Frappe is heavy. It runs in the "reports" queue as the
   user who asked for it (`frappe/utils/background_jobs.py:252` sets that user). The panel asks
   for the result with the job id. Only the same user reads it.
4. When the report has a company column, only the rows of the user's own companies stay. A row
   with an empty company, such as a total row over every company, is dropped as well.

PDF download:

1. The record must exist and the user needs both the "read" and the "print" right on it. The
   record rules of the access engine answer `frappe.has_permission`. Every refusal is a 403, also
   for a record that does not exist, so the answer never tells which records exist.
2. A named print format must belong to the record's document type, be a document print format,
   be enabled and not be a raw printing format.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import frappe

CONTEXT = "platform_core.panel_reports"
REPORTS_QUEUE = "reports"
JOB_METHOD = "platform_core.access.panel_reports.run_queued_report"
RESULT_KEY = "platform_core:panel_report"
# A queued result stays for one hour. The panel reads it before then or runs the report again.
RESULT_TTL_SECONDS = 3600
# One answer carries at most this many rows. `truncated` tells the panel that more exist.
MAX_ROWS = 500
MAX_FILTER_BYTES = 16_384
MAX_NAME_LENGTH = 140
COMPANY_DOCTYPE = "Company"
COMPANY_FIELD = "company"
STANDARD_PRINT_FORMAT = "Standard"
QUEUED, RUNNING, DONE, REFUSED, FAILED = "queued", "running", "done", "refused", "failed"


def _text(raw: object, label: str) -> str:
	if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_NAME_LENGTH:
		frappe.throw(frappe._("{0} is not valid.", context=CONTEXT).format(label), frappe.ValidationError)
	return raw.strip()


def _refuse(message: str) -> None:
	frappe.throw(message, frappe.PermissionError)


def report_gate(report_name: str, user: str | None = None) -> None:
	"""The `GuardedReport` gate of the access engine. Raises `frappe.PermissionError`."""
	from platform_core.access import reports

	reports.guard(report_name, user)


def execute_report(report_name: str, filters: dict) -> dict:
	"""Run the report through Frappe, which reaches `GuardedReport` (`frappe/desk/query_report.py:249`)."""
	from frappe.desk.query_report import run

	return run(report_name=report_name, filters=filters, ignore_prepared_report=True)


def user_companies(user: str) -> list[str]:
	"""The companies of the user: global "Company" user permissions, or default when unrestricted."""
	from frappe.permissions import get_user_permissions

	entries = get_user_permissions(user).get(COMPANY_DOCTYPE, [])
	if entries:
		return [row["doc"] for row in entries if not row.get("applicable_for") and row.get("doc")]
	default = frappe.defaults.get_user_default(COMPANY_DOCTYPE, user)
	return [default] if default else []


def _company_subtree(target: str, permitted: set[str]) -> set[str]:
	list_fn = getattr(frappe, "get_list", None)
	if not callable(list_fn) or not frappe.has_permission(COMPANY_DOCTYPE, "read"):
		return {target}
	from platform_core.sdk.company_hierarchy import company_node_from_row, subtree_names

	rows = list_fn(
		COMPANY_DOCTYPE,
		fields=["name", "company_name", "parent_company", "is_group", "lft", "rgt"],
		order_by="lft asc",
	)
	subtree = subtree_names([company_node_from_row(row) for row in (rows or ())], target)
	return (subtree & permitted) if subtree else {target}


def company_bound(doctype: str | None) -> bool:
	"""Does the document type belong to a company? It does when it has a link field to "Company"."""
	if not doctype:
		return False
	fields = getattr(frappe.get_meta(doctype), "fields", None) or []
	return any(
		getattr(field, "fieldtype", None) == "Link" and getattr(field, "options", None) == COMPANY_DOCTYPE
		for field in fields
	)


def parse_filters(filters: object) -> dict:
	"""The report filters as a dictionary. A JSON text is read. Anything else is refused."""
	if filters in (None, ""):
		return {}
	if isinstance(filters, str):
		if len(filters.encode()) > MAX_FILTER_BYTES:
			frappe.throw(
				frappe._("The report filters are too large.", context=CONTEXT), frappe.ValidationError
			)
		try:
			filters = json.loads(filters)
		except ValueError:
			filters = None
	if not isinstance(filters, dict):
		frappe.throw(frappe._("The report filters are not valid.", context=CONTEXT), frappe.ValidationError)
	return filters


class CompanyScope:
	"""Keeps only the rows of the user's own companies when the report shows a company."""

	def __init__(self, companies: Iterable[str] | None):
		# None means no limit. Only Administrator gets it.
		self.companies = None if companies is None else set(companies)

	@staticmethod
	def company_column(columns: list) -> tuple[int, str] | None:
		for index, column in enumerate(columns):
			if not isinstance(column, Mapping):
				continue
			fieldname = column.get("fieldname")
			is_link = column.get("fieldtype") == "Link" and column.get("options") == COMPANY_DOCTYPE
			if fieldname == COMPANY_FIELD or is_link:
				return index, fieldname
		return None

	def rows(self, columns: list, rows: list) -> list:
		found = self.company_column(columns)
		if self.companies is None or found is None:
			return list(rows)
		index, fieldname = found
		kept = []
		for row in rows:
			if isinstance(row, Mapping):
				company = row.get(fieldname)
			elif isinstance(row, list | tuple):
				company = row[index] if index < len(row) else None
			else:
				company = None
			if company and company in self.companies:
				kept.append(row)
		return kept


class ResultStore:
	"""Queued report results in the site cache. Each record names the user who queued it."""

	def key(self, job_id: str) -> str:
		return f"{RESULT_KEY}:{job_id}"

	def put(self, job_id: str, record: dict) -> None:
		frappe.cache.set_value(self.key(job_id), record, expires_in_sec=RESULT_TTL_SECONDS)

	def get(self, job_id: str) -> dict | None:
		record = frappe.cache.get_value(self.key(job_id))
		return record if isinstance(record, dict) else None


class PanelReportRunner:
	"""Runs a report for the panel. Heavy reports go to the "reports" queue."""

	def __init__(self, store: ResultStore | None = None):
		self.store = store or ResultStore()

	def start(self, user: str, report_name: object, filters: object = None) -> dict:
		name = _text(report_name, "report_name")
		values = parse_filters(filters)
		report = self.check(user, name)
		self._requested_companies(user, name, values)
		if getattr(report, "prepared_report", 0):
			job_id = secrets.token_hex(16)
			# The record is written before the job starts, so the worker always finds it.
			self.store.put(job_id, {"owner": user, "report": name, "status": QUEUED})
			frappe.enqueue(
				JOB_METHOD,
				queue=REPORTS_QUEUE,
				# `job_id` is Frappe's own argument of `enqueue`, so the job gets the key as `result_key`.
				result_key=job_id,
				owner=user,
				report_name=name,
				filters=values,
			)
			return {"status": QUEUED, "job_id": job_id, "report": name}
		return {"status": DONE, "report": name, **self.report_rows(user, report, values)}

	def poll(self, user: str, job_id: object) -> dict:
		key = _text(job_id, "job_id")
		record = self.store.get(key)
		if not record or record.get("owner") != user:
			# A job of another user and an unknown job get the same answer.
			_refuse(frappe._("You may not read this report result.", context=CONTEXT))
		answer = {field: stored for field, stored in record.items() if field != "owner"}
		answer["job_id"] = key
		if record.get("status") == DONE:
			# A stored result is read later. The rights and companies of that moment decide.
			report = self.check(user, record.get("report"))
			answer["result"] = self.narrow(
				user, report, answer.get("columns") or [], answer.get("result") or []
			)
		return answer

	def check(self, user: str, report_name: str):
		"""Refuse with 403 unless the user may run the report. Returns the Report document."""
		try:
			report = frappe.get_doc("Report", report_name)
		except frappe.DoesNotExistError:
			report = None
		if (
			report is None
			or not report.is_permitted()
			or not frappe.has_permission(report.ref_doctype, "report", user=user)
		):
			_refuse(frappe._("You may not run report {0}.", context=CONTEXT).format(report_name))
		report_gate(report_name, user)
		return report

	def _requested_companies(self, user: str, report_name: str, filters: Mapping) -> set[str] | None:
		if user == "Administrator":
			return None
		permitted = set(user_companies(user))
		requested = filters.get(COMPANY_FIELD)
		if requested in (None, ""):
			return permitted
		if not isinstance(requested, str) or not requested.strip() or requested.strip() not in permitted:
			_refuse(frappe._("You may not run report {0}.", context=CONTEXT).format(report_name))
		return _company_subtree(requested.strip(), permitted)

	def report_rows(self, user: str, report, filters: dict) -> dict:
		allowed = self._requested_companies(user, report.name, filters)
		report_output = execute_report(report.name, filters) or {}
		columns = list(report_output.get("columns") or [])
		rows = self.narrow(user, report, columns, list(report_output.get("result") or []), allowed)
		return {"columns": columns, "result": rows[:MAX_ROWS], "truncated": len(rows) > MAX_ROWS}

	def narrow(
		self, user: str, report, columns: list, rows: list, allowed: Iterable[str] | None = None
	) -> list:
		"""Only the rows of the user's companies. A company report without a company column is refused."""
		if user == "Administrator":
			return list(rows)
		scope = CompanyScope(user_companies(user) if allowed is None else allowed)
		if scope.company_column(columns) is None and company_bound(report.ref_doctype):
			# The rows belong to companies, but nothing in them tells which one.
			_refuse(
				frappe._("Report {0} does not show the company of its rows.", context=CONTEXT).format(
					report.name
				)
			)
		return scope.rows(columns, rows)

	def run_job(self, job_id: str, owner: str, report_name: str, filters: dict) -> None:
		"""The worker part. It runs as `owner` and asks the gate again before it reads data."""
		record = self.store.get(job_id) or {"owner": owner, "report": report_name}
		if frappe.session.user != owner or record.get("owner") != owner:
			self.store.put(job_id, {**record, "status": REFUSED})
			return
		self.store.put(job_id, {**record, "status": RUNNING})
		try:
			report = self.check(owner, report_name)
			outcome = {"status": DONE, **self.report_rows(owner, report, filters)}
		except frappe.PermissionError:
			outcome = {"status": REFUSED}
		except Exception:
			self.store.put(job_id, {**record, "status": FAILED})
			raise
		self.store.put(job_id, {**record, **outcome})


def run_queued_report(result_key: str, owner: str, report_name: str, filters: dict | None = None) -> None:
	"""Job of the "reports" queue. `frappe.enqueue` names it with `JOB_METHOD`."""
	PanelReportRunner().run_job(result_key, owner, report_name, filters or {})


@dataclass(frozen=True)
class PdfFile:
	filename: str
	content: bytes


class RecordPdfService:
	"""Makes the PDF of one record after the record right and the print format are checked."""

	def render(self, user: str, doctype: object, name: object, print_format: object = None) -> PdfFile:
		doctype = _text(doctype, "doctype")
		name = _text(name, "name")
		requested = None if print_format in (None, "") else _text(print_format, "print_format")
		doc = self.readable_record(user, doctype, name)
		format_name = self.print_format(doctype, requested)
		content = frappe.get_print(doctype, name, format_name, doc=doc, as_pdf=True)
		safe_name = name.replace(" ", "-").replace("/", "-")
		return PdfFile(filename=f"{safe_name}.pdf", content=content)

	def readable_record(self, user: str, doctype: str, name: str):
		refusal = frappe._("You may not print this record.", context=CONTEXT)
		try:
			doc = frappe.get_doc(doctype, name)
		except frappe.DoesNotExistError:
			doc = None
		if doc is None:
			_refuse(refusal)
		for ptype in ("read", "print"):
			if not frappe.has_permission(doctype, ptype, doc=doc, user=user):
				_refuse(refusal)
		return doc

	def print_format(self, doctype: str, requested: str | None) -> str:
		name = requested or frappe.get_meta(doctype).default_print_format or STANDARD_PRINT_FORMAT
		if name == STANDARD_PRINT_FORMAT:
			return name
		row = frappe.db.get_value(
			"Print Format",
			name,
			["name", "doc_type", "disabled", "raw_printing", "print_format_for"],
			as_dict=True,
		)
		if (
			not row
			or row.doc_type != doctype
			or row.disabled
			or row.raw_printing
			or (row.print_format_for or "DocType") != "DocType"
		):
			_refuse(frappe._("This print format cannot print this record.", context=CONTEXT))
		return row.name


def runner() -> PanelReportRunner:
	return PanelReportRunner()


def pdf_service() -> RecordPdfService:
	return RecordPdfService()
