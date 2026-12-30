# SPDX-License-Identifier: MIT
"""CC-P228 (G-101): the company administrator lists and exports the audit records of its site.

Frappe keeps three audit record types that had no endpoint until now:

- “Activity Log”: sign-in, sign-out and other activity of a user.
- “Access Log”: reports and files that a user exported or opened.
- “Version”: the field changes of a record.

The types themselves stay readable only by a System Manager. `AuditRecordService` gives a page of
rows, or a CSV file, to the company administrator: the “System Manager” and “Tenant Admin” roles of
`tenant_admin.require_manager`. Nobody else gets a row.

Every row has the same columns, whatever its type. A “Version” row names the changed fields only.
The old and new values stay in the record, so a password-like value never leaves in a file.
An “Access Log” row leaves out `page` and `filters`. Frappe keeps the whole HTML of a PDF report
in `page`, so the rows of that report would leave with it.

The service takes its record store and its caller through the constructor. The Frappe adapters
are in `platform_core.api.access`. This module imports no framework code.

CC-P361: the support operator reads the same report through `OperatorAuditReportService`. The
operator needs an active support approval of this site that names `OPERATOR_REPORT_SCOPE`. The
report holds no personal data as plain text: user names become stable pseudonyms, IP addresses are
left out and personal values in free text are masked. Every read is written to the audit records.

Contract: `contracts/platform_core-access.openapi.yaml`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from platform_core.invoice_export import CSV_CONTENT_TYPE, CSV_FORMATS, rows_to_csv
from platform_core.privacy.masking import mask_text

MANAGER_ROLES = frozenset({"System Manager", "Tenant Admin"})
MAX_PAGE_LENGTH = 100
DEFAULT_PAGE_LENGTH = 20
MAX_EXPORT_ROWS = 5000
MAX_NAME = 140
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
COLUMNS = (
	"record_type",
	"name",
	"created_at",
	"user",
	"reference_doctype",
	"reference_name",
	"action",
	"status",
	"details",
	"ip_address",
)


class AuditAccessDeniedError(PermissionError):
	"""The caller is not the company administrator of this site."""


class InvalidAuditQueryError(ValueError):
	"""A filter, a page number or a file format is not allowed."""


@dataclass(frozen=True, slots=True)
class AuditSource:
	"""Where one audit record type keeps its rows and which fields carry the shared columns."""

	record_type: str
	user_field: str
	doctype_field: str
	fields: tuple[str, ...]


SOURCES = {
	"Activity Log": AuditSource(
		"Activity Log",
		user_field="user",
		doctype_field="reference_doctype",
		fields=(
			"name",
			"creation",
			"user",
			"operation",
			"status",
			"subject",
			"reference_doctype",
			"reference_name",
			"ip_address",
		),
	),
	"Access Log": AuditSource(
		"Access Log",
		user_field="user",
		doctype_field="export_from",
		fields=(
			"name",
			"creation",
			"user",
			"export_from",
			"reference_document",
			"file_type",
			"method",
			"report_name",
		),
	),
	"Version": AuditSource(
		"Version",
		user_field="owner",
		doctype_field="ref_doctype",
		fields=("name", "creation", "owner", "ref_doctype", "docname", "data"),
	),
}
RECORD_TYPES = tuple(SOURCES)


class AuditCaller(Protocol):
	"""The signed-in caller of the current site."""

	def user(self) -> str: ...

	def roles(self) -> set[str]: ...


class AuditRecordStore(Protocol):
	"""Read-only access to the rows of one audit record type, the newest first."""

	def fetch(
		self, source: AuditSource, filters: list[list[Any]], start: int, limit: int
	) -> Sequence[Mapping[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class AuditQuery:
	"""The filters of a list or an export. All dates are whole days and both ends are included."""

	record_type: str
	user: str | None = None
	from_date: date | None = None
	to_date: date | None = None
	reference_doctype: str | None = None

	@classmethod
	def parse(
		cls,
		record_type: object,
		user: object = None,
		from_date: object = None,
		to_date: object = None,
		reference_doctype: object = None,
	) -> AuditQuery:
		if not isinstance(record_type, str) or record_type not in SOURCES:
			raise InvalidAuditQueryError("record_type must be one of: " + ", ".join(RECORD_TYPES))
		first = _day(from_date, "from_date")
		last = _day(to_date, "to_date")
		if first and last and first > last:
			raise InvalidAuditQueryError("from_date must not be after to_date")
		return cls(
			record_type=record_type,
			user=_name(user, "user"),
			from_date=first,
			to_date=last,
			reference_doctype=_name(reference_doctype, "reference_doctype"),
		)

	@property
	def source(self) -> AuditSource:
		return SOURCES[self.record_type]

	def filters(self) -> list[list[Any]]:
		source = self.source
		filters: list[list[Any]] = []
		if self.user:
			filters.append([source.user_field, "=", self.user])
		if self.reference_doctype:
			filters.append([source.doctype_field, "=", self.reference_doctype])
		if self.from_date:
			filters.append(["creation", ">=", f"{self.from_date.isoformat()} 00:00:00"])
		if self.to_date:
			filters.append(["creation", "<=", f"{self.to_date.isoformat()} 23:59:59.999999"])
		return filters


@dataclass(frozen=True, slots=True)
class AuditExport:
	"""A CSV file ready to be sent to the company administrator."""

	filename: str
	content_type: str
	content: bytes


def _name(given: object, field: str) -> str | None:
	if given in (None, ""):
		return None
	if not isinstance(given, str) or len(given) > MAX_NAME or not given.strip():
		raise InvalidAuditQueryError(f"{field} must be a name")
	return given.strip()


def _day(given: object, field: str) -> date | None:
	if given in (None, ""):
		return None
	try:
		if not isinstance(given, str) or not _DAY.fullmatch(given):
			raise ValueError
		return date.fromisoformat(given)
	except ValueError:
		raise InvalidAuditQueryError(f"{field} must be a date in the form YYYY-MM-DD") from None


def _whole(given: object, field: str, low: int, high: int | None) -> int:
	try:
		number = int(given)  # type: ignore[arg-type]
	except (TypeError, ValueError):
		number = None
	if number is None or isinstance(given, bool) or number < low or (high is not None and number > high):
		raise InvalidAuditQueryError(f"{field} must be a whole number in range")
	return number


def _text(cell: Any) -> str | None:
	if cell in (None, ""):
		return None
	return str(cell)


def _changed_fields(version_data: Any) -> str | None:
	"""The names of the changed fields of a Version. The old and new values are left out."""
	try:
		parsed = json.loads(version_data) if isinstance(version_data, str) else version_data
	except ValueError:
		return None
	if not isinstance(parsed, dict):
		return None
	names: list[str] = []
	for key in ("changed", "added", "removed", "row_changed"):
		for entry in parsed.get(key) or ():
			if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):
				names.append(entry[0])
	return ", ".join(dict.fromkeys(names)) or None


def _row(source: AuditSource, row: Mapping[str, Any]) -> dict[str, str | None]:
	"""One audit row with the shared columns."""
	shared = {"record_type": source.record_type, "name": str(row["name"]), "created_at": str(row["creation"])}
	if source.record_type == "Activity Log":
		return {
			**shared,
			"user": _text(row.get("user")),
			"reference_doctype": _text(row.get("reference_doctype")),
			"reference_name": _text(row.get("reference_name")),
			"action": _text(row.get("operation")),
			"status": _text(row.get("status")),
			"details": _text(row.get("subject")),
			"ip_address": _text(row.get("ip_address")),
		}
	if source.record_type == "Access Log":
		return {
			**shared,
			"user": _text(row.get("user")),
			"reference_doctype": _text(row.get("export_from")),
			"reference_name": _text(row.get("reference_document")),
			"action": _text(row.get("method")) or _text(row.get("file_type")),
			"status": None,
			"details": _text(row.get("report_name")),
			"ip_address": None,
		}
	return {
		**shared,
		"user": _text(row.get("owner")),
		"reference_doctype": _text(row.get("ref_doctype")),
		"reference_name": _text(row.get("docname")),
		"action": "changed",
		"status": None,
		"details": _changed_fields(row.get("data")),
		"ip_address": None,
	}


class AuditRecordService:
	"""Lists and exports audit records for the company administrator of the current site."""

	def __init__(self, *, store: AuditRecordStore, caller: AuditCaller) -> None:
		self._store = store
		self._caller = caller

	def check_permission(self) -> None:
		if self._caller.user() == "Administrator":
			return
		if not set(self._caller.roles()) & MANAGER_ROLES:
			raise AuditAccessDeniedError("Only the company administrator can read audit records.")

	def list_page(self, query: AuditQuery, start: object = 0, page_length: object = None) -> dict:
		"""A page of rows, the newest first. `has_more` is true when a next page exists."""
		self.check_permission()
		first = _whole(0 if start in (None, "") else start, "start", 0, None)
		length = _whole(
			DEFAULT_PAGE_LENGTH if page_length in (None, "") else page_length, "page_length", 1, MAX_PAGE_LENGTH
		)
		rows = self._store.fetch(query.source, query.filters(), first, length + 1)
		return {
			"record_type": query.record_type,
			"records": [_row(query.source, row) for row in rows[:length]],
			"start": first,
			"page_length": length,
			"has_more": len(rows) > length,
		}

	def export_csv(self, query: AuditQuery, file_format: object = "csv") -> AuditExport:
		"""Every row that matches the filters, as one CSV file. Too many rows are refused."""
		self.check_permission()
		if not isinstance(file_format, str) or file_format not in CSV_FORMATS:
			raise InvalidAuditQueryError("file_format must be one of: " + ", ".join(CSV_FORMATS))
		rows = self._store.fetch(query.source, query.filters(), 0, MAX_EXPORT_ROWS + 1)
		if len(rows) > MAX_EXPORT_ROWS:
			raise InvalidAuditQueryError(f"More than {MAX_EXPORT_ROWS} rows match. Narrow the filters.")
		table = [_row(query.source, row) for row in rows]
		stem = query.record_type.lower().replace(" ", "-")
		return AuditExport(
			filename=f"audit-{stem}.csv",
			content_type=CSV_CONTENT_TYPE,
			content=rows_to_csv(table, COLUMNS, file_format=file_format).encode("utf-8"),
		)


# CC-P361: the record scope that a support approval names to open this report to the operator.
OPERATOR_REPORT_SCOPE = ("Access Audit Report", "kvkk")
OPERATOR_REPORT_NAME = "KVKK Access Audit Report"
PSEUDONYM_PREFIX = "user-"
PSEUDONYM_LENGTH = 16


class OperatorApproval(Protocol):
	"""The support approval check of the signed-in operator."""

	def require_report_approval(self) -> str:
		"""The approval ID, or `AuditAccessDeniedError` when no active approval names the report."""
		...


class AuditReadLog(Protocol):
	"""Writes one audit record for one read of the report."""

	def record_read(self, *, record_type: str, approval_id: str, filters: Mapping[str, Any]) -> None: ...


def pseudonym(user: str | None, secret: bytes) -> str | None:
	"""A stable name for `user` on this site. The site secret keeps it from being reversed."""
	if user is None:
		return None
	digest = hmac.new(secret, user.encode("utf-8"), hashlib.sha256).hexdigest()
	return PSEUDONYM_PREFIX + digest[:PSEUDONYM_LENGTH]


class OperatorAuditReportService:
	"""The access audit report of the current site for the support operator (CC-P361)."""

	def __init__(
		self, *, store: AuditRecordStore, approval: OperatorApproval, read_log: AuditReadLog, secret: bytes
	) -> None:
		if not secret:
			raise AuditAccessDeniedError("The site has no secret for pseudonyms.")
		self._store = store
		self._approval = approval
		self._read_log = read_log
		self._secret = secret

	def _masked(self, row: dict[str, str | None]) -> dict[str, str | None]:
		masked = dict(row)
		masked["user"] = pseudonym(row["user"], self._secret)
		masked["ip_address"] = None
		if row["reference_doctype"] == "User":
			masked["reference_name"] = pseudonym(row["reference_name"], self._secret)
		for column in ("reference_name", "details"):
			if masked[column] is not None:
				masked[column] = mask_text(masked[column])
		return masked

	def check_permission(self) -> str:
		"""The ID of the operator's active approval for the report, or `AuditAccessDeniedError`."""
		return self._approval.require_report_approval()

	def list_page(self, query: AuditQuery, start: object = 0, page_length: object = None) -> dict:
		"""A page of masked rows, the newest first. The read is logged before the rows leave."""
		approval_id = self.check_permission()
		if query.user is not None:
			raise InvalidAuditQueryError("user is not a filter of the operator report")
		first = _whole(0 if start in (None, "") else start, "start", 0, None)
		length = _whole(
			DEFAULT_PAGE_LENGTH if page_length in (None, "") else page_length, "page_length", 1, MAX_PAGE_LENGTH
		)
		rows = self._store.fetch(query.source, query.filters(), first, length + 1)
		self._read_log.record_read(
			record_type=query.record_type,
			approval_id=approval_id,
			filters={
				"approval_id": approval_id,
				"record_type": query.record_type,
				"from_date": query.from_date.isoformat() if query.from_date else None,
				"to_date": query.to_date.isoformat() if query.to_date else None,
				"reference_doctype": query.reference_doctype,
				"start": first,
				"page_length": length,
			},
		)
		return {
			"record_type": query.record_type,
			"approval_id": approval_id,
			"records": [self._masked(_row(query.source, row)) for row in rows[:length]],
			"start": first,
			"page_length": length,
			"has_more": len(rows) > length,
		}
