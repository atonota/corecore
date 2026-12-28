"""G-70: export the panel list as a CSV file.

The export reads rows with `frappe.get_list`, so DocType rights, user permissions, permission
query conditions (PLT Access Rule) and the list filter apply exactly as in the panel list.
Columns come from the visible schema of `shell.metadata.get_doctype`. Hidden, password and
restricted fields are never exported, and a filter or sort on them is refused too, so a person
cannot learn their values from the row order or the row count.
Text that starts like a formula gets a leading apostrophe, so a spreadsheet shows the text and
does not run it (CC-194). Numbers stay numbers, and text stays text.
The file is written by the CSV writer of the invoice export. The delimiter and the decimal mark
follow the `locale.formats` of the user unless the request names them. With `bom` the file
starts with the UTF-8 byte order mark, so a spreadsheet reads Turkish letters (CC-P276).
Frappe's `build_csv_response` takes neither a delimiter nor a byte order mark, so the file is sent
as a download response instead.
Contract: `contracts/platform_core-collection.openapi.yaml`.
"""

import json
import re
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Literal

import frappe
from frappe.model import NO_VALUE_FIELDS
from frappe.utils import cstr
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic import ValidationError as QueryValidationError

from platform_core.invoice_export import CsvLayout, CsvTableWriter
from platform_core.shell.collection import FIELD_PATTERN, InvalidSummaryQuery, filter_rows
from platform_core.shell.field_purpose import EXPORT_PURPOSE, FieldPurposeGuard
from platform_core.shell.metadata import TABLE_FIELD_TYPES, get_doctype
from platform_core.shell.request_policy import FRAMEWORK_PARAMETERS
from platform_core.shell.session_locale import (
	IdentityViewMasker,
	user_decimal_mark,
)

MAX_ROWS = 5000
MAX_FIELDS = 50
# The file stops before this many bytes of cell text, so long text fields cannot fill the memory.
MAX_TEXT_BYTES = 8 * 1024 * 1024
NAME_PART = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
# Standard columns that every readable record has. They hold no field value of the DocType.
STANDARD_COLUMNS = ("name", "creation", "modified")
# A spreadsheet runs a cell as a formula when its text starts with one of these characters.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class ExportQuery(BaseModel):
	model_config = ConfigDict(extra="forbid")

	doctype: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]
	fields: Annotated[str, StringConstraints(max_length=8192)] | None = None
	filters: Annotated[str, StringConstraints(max_length=8192)] | None = None
	sort: Annotated[str, StringConstraints(pattern=FIELD_PATTERN, max_length=140)] = "modified"
	direction: Literal["asc", "desc"] = "desc"
	limit: int = Field(default=MAX_ROWS, ge=1, le=MAX_ROWS)
	delimiter: Literal[",", ";", "\t"] | None = None
	decimal_separator: Literal[".", ","] | None = None
	bom: bool = False


def invalid_query() -> None:
	frappe.throw(
		frappe._("The list export parameters are invalid.", context="shell.list_export"),
		InvalidSummaryQuery,
	)


def read_query() -> ExportQuery:
	params = {key: argument for key, argument in frappe.form_dict.items() if key not in FRAMEWORK_PARAMETERS}
	try:
		return ExportQuery.model_validate(params)
	except QueryValidationError:
		invalid_query()


def exportable_fields(schema: dict) -> dict[str, dict]:
	"""Return the value fields a person may see in the list, keyed by field name."""
	fields = {}
	for field in schema["fields"]:
		if (
			field.get("hidden")
			or field.get("sensitivity") != "standard"
			or field["fieldtype"] == "Password"
			or field["fieldtype"] in NO_VALUE_FIELDS
			or field["fieldtype"] in TABLE_FIELD_TYPES
		):
			continue
		fields[field["fieldname"]] = field
	return fields


def list_rules_cover_record_rules(doctype: str, checks: dict, conditions: dict) -> bool:
	"""frappe.get_list runs list conditions but not has_permission hooks.

	A DocType whose record check has no list condition could leak rows, so it is not exported.
	`checks` and `conditions` are the has_permission and permission_query_conditions hooks.
	"""
	return all(not checks.get(key) or conditions.get(key) for key in (doctype, "*"))


def require_list_rules(doctype: str, get_hooks: Callable) -> None:
	"""Refuse a list, count or export read of a DocType whose record check has no list condition.

	The list, the summary total and the export share this check, so none of them shows a record or a
	count that the record check hides, such as the records of another company (TEN-07).
	`get_hooks` is the caller's `frappe.get_hooks`.
	"""
	hooks = get_hooks("has_permission") or {}, get_hooks("permission_query_conditions") or {}
	if not list_rules_cover_record_rules(doctype, *hooks):
		raise frappe.PermissionError


def name_is_exportable(autoname: str | None, fields: dict[str, dict]) -> bool:
	"""The record id is not exported when it is built from a field the person may not export."""
	rule = (autoname or "").strip()
	if rule.startswith("field:"):
		parts = [rule.removeprefix("field:").strip()]
	elif rule.startswith("format:"):
		parts = NAME_PART.findall(rule)
	else:
		parts = []
	return all(part in fields for part in parts)


def default_columns(schema: dict, fields: dict[str, dict], with_name: bool) -> list[str]:
	"""The panel list columns: the record id, the title field and the in_list_view fields."""
	columns = ["name"] if with_name else []
	title = schema.get("title_field")
	if title in fields:
		columns.append(title)
	columns.extend(name for name, field in fields.items() if field.get("in_list_view"))
	return list(dict.fromkeys(columns))[:MAX_FIELDS]


def requested_columns(raw: str, schema_fields: set[str], allowed: set[str]) -> list[str]:
	try:
		columns = json.loads(raw)
	except ValueError:
		invalid_query()
	if (
		not isinstance(columns, list)
		or not columns
		or len(columns) > MAX_FIELDS
		or not all(isinstance(name, str) and re.fullmatch(FIELD_PATTERN, name) for name in columns)
	):
		invalid_query()
	check_fields(columns, schema_fields, allowed)
	return list(dict.fromkeys(columns))


def check_fields(names, schema_fields: set[str], allowed: set[str]) -> None:
	"""An unknown field is a bad request. A known field the person may not export is refused."""
	for name in names:
		if not isinstance(name, str) or not re.fullmatch(FIELD_PATTERN, name):
			invalid_query()
		if name in allowed:
			continue
		if name in schema_fields:
			raise frappe.PermissionError
		invalid_query()


def safe_text(text: str) -> str:
	"""Put an apostrophe before text that starts like a formula. The text is shown, never run."""
	return "'" + text if text.startswith(FORMULA_START) else text


def cell(stored):
	"""One CSV cell. A number stays a number. Any other value is written as safe text."""
	if stored is None:
		return ""
	if isinstance(stored, bool):
		return int(stored)
	if isinstance(stored, (int, float)):
		return stored
	if isinstance(stored, Decimal):
		return float(stored)
	return safe_text(cstr(stored))


def csv_layout(query: ExportQuery, decimal_mark: str) -> CsvLayout:
	"""Delimiter, decimal mark and byte order mark of the file (CC-P276).

	The request wins. Otherwise the decimal mark is the one of the user's screen, and a comma decimal mark gets a
	semicolon delimiter, so a spreadsheet of that region splits the columns.
	"""
	decimal_separator = query.decimal_separator or decimal_mark
	delimiter = query.delimiter or (";" if decimal_separator == "," else ",")
	try:
		return CsvLayout(
			delimiter=delimiter, decimal_separator=decimal_separator, bom=query.bom, quote_text=True
		)
	except ValueError:
		invalid_query()


def send_csv_file(table: list[list], filename: str, layout: CsvLayout) -> None:
	"""Put the CSV bytes into the Frappe response as an attachment."""
	frappe.local.response["type"] = "download"
	frappe.local.response["filename"] = f"{filename}.csv"
	frappe.local.response["filecontent"] = CsvTableWriter(layout).encode(table)
	frappe.local.response["content_type"] = "text/csv; charset=utf-8"
	frappe.local.response["display_content_as"] = "attachment"


def export_list(
	query: ExportQuery,
	user: str,
	view_masker: IdentityViewMasker | None = None,
	*,
	purpose_guard: FieldPurposeGuard | None = None,
) -> None:
	"""Put the CSV file of the readable rows into the Frappe response."""
	layout = csv_layout(query, user_decimal_mark(user))
	schema = get_doctype(
		query.doctype,
		user,
		purpose=EXPORT_PURPOSE,
		purpose_guard=purpose_guard,
	)["schema"]
	doctype = schema["name"]
	meta = frappe.get_meta(doctype)
	if meta.issingle or meta.is_virtual:
		invalid_query()
	require_list_rules(doctype, frappe.get_hooks)
	masker = IdentityViewMasker() if view_masker is None else view_masker
	fields = exportable_fields(schema)
	docfield_names = {field.fieldname for field in meta.fields}
	masked_export_fields = masker.masked_fields_for_export(doctype, docfield_names, user)
	unmasked_fields = {
		fieldname: field_meta
		for fieldname, field_meta in fields.items()
		if fieldname not in masked_export_fields
	}
	allowed = set(fields) | set(STANDARD_COLUMNS)
	with_name = name_is_exportable(meta.autoname, unmasked_fields)
	if not with_name:
		allowed.discard("name")
	known = docfield_names | set(STANDARD_COLUMNS)

	columns = (
		requested_columns(query.fields, known, allowed)
		if query.fields is not None
		else default_columns(schema, fields, with_name)
	)
	if not columns:
		invalid_query()
	conditions = filter_rows(query.filters, doctype)
	filter_and_sort_allowed = allowed - masked_export_fields
	check_fields([condition[0] for condition in conditions], known, filter_and_sort_allowed)
	check_fields([query.sort], known, filter_and_sort_allowed)

	tie_break = "name" if with_name else "creation"
	rows = frappe.get_list(
		doctype,
		fields=columns,
		filters=conditions,
		# The tie-break column is "name" only when the id itself may be exported.
		order_by=f"`tab{doctype}`.`{query.sort}` {query.direction}, `tab{doctype}`.`{tie_break}` asc",
		limit_page_length=query.limit + 1,
		user=user,
		as_list=True,
	)
	truncated = len(rows) > query.limit
	rows = rows[: query.limit]
	if masked_export_fields & set(columns):
		rows = [
			tuple(
				masker.mask_field_for_export(doctype, column_name, stored, user)
				for column_name, stored in zip(columns, row, strict=False)
			)
			for row in rows
		]
	text_bytes = 0
	for count, row in enumerate(rows):
		text_bytes += sum(len(cstr(stored).encode()) for stored in row)
		if text_bytes > MAX_TEXT_BYTES:
			rows, truncated = rows[:count], True
			break
	labels = [
		safe_text(
			frappe._("ID", context="shell.list_export")
			if name == "name"
			else (fields[name].get("label") if name in fields else None) or name
		)
		for name in columns
	]
	table = [labels, *([cell(stored) for stored in row] for row in rows)]
	filename = re.sub(r"[^A-Za-z0-9_-]+", "-", doctype).strip("-") or "export"
	send_csv_file(table, filename, layout)
	frappe.local.response_headers.update(
		{
			"X-Export-Truncated": "1" if truncated else "0",
			"X-Content-Type-Options": "nosniff",
		}
	)
