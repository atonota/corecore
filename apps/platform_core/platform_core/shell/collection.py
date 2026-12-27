"""Read grouped summaries from the same permitted rows as the native document list."""

import json
import math
import re
from typing import Annotated, Literal

import frappe
from frappe.model import get_permitted_fields, numeric_fieldtypes
from frappe.model.document import get_controller
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic import ValidationError as QueryValidationError
from pypika import functions
from pypika.terms import AnalyticFunction

from platform_core.shell import session_locale
from platform_core.shell.field_purpose import (
	DISPLAY_PURPOSE,
	FieldPurposeGuard,
	field_purpose_guard,
)
from platform_core.shell.list_search_metrics import (
	COUNTED_FLAG,
	default_list_search_tracker,
	has_list_search_filter,
)
from platform_core.shell.request_policy import FRAMEWORK_PARAMETERS
from platform_core.shell.session_locale import IdentityViewMasker

FIELD_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"
FIELD_NAME = Annotated[str, StringConstraints(pattern=FIELD_PATTERN, max_length=140)]
FILTER_OPERATORS = {"=", "!=", ">", ">=", "<", "<=", "like", "not like", "in", "not in", "between", "is"}
MAX_GROUPS = 100
# O-85: one list page holds at most this many rows, whatever the request asks for.
MAX_PAGE_LENGTH = 20
# A deeper offset is refused instead of making the database scan past it.
MAX_LIST_START = 1_000_000
ORDER_PATTERN = r"^([A-Za-z_][A-Za-z0-9_]*)(?: (asc|desc))?$"
CHILD_SCOPE = ("parent", "parenttype", "parentfield")
TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}


class InvalidSummaryQuery(frappe.ValidationError):
	http_status_code = 400


class InvalidListQuery(frappe.ValidationError):
	pass


class SummaryQuery(BaseModel):
	model_config = ConfigDict(extra="forbid")

	doctype: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]
	group_by: FIELD_NAME
	aggregate: Literal["sum", "avg"] | None = None
	aggregate_field: FIELD_NAME | None = None
	filters: Annotated[str, StringConstraints(max_length=8192)] | None = None
	limit: int = Field(default=MAX_GROUPS, ge=1, le=MAX_GROUPS)


def invalid_query() -> None:
	frappe.throw(
		frappe._("The collection summary parameters are invalid.", context="shell.collection"),
		InvalidSummaryQuery,
	)


class ListQuery(BaseModel):
	model_config = ConfigDict(extra="forbid")

	doctype: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]
	parent: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)] | None = (
		None
	)
	fields: Annotated[str, StringConstraints(max_length=8192)] | None = None
	filters: Annotated[str, StringConstraints(max_length=8192)] | None = None
	search: Annotated[str, StringConstraints(max_length=200)] | None = None
	order_by: Annotated[str, StringConstraints(max_length=1000)] | None = None
	limit_start: int = Field(default=0, ge=0, le=MAX_LIST_START)
	limit_page_length: int = Field(default=MAX_PAGE_LENGTH, ge=1)


def invalid_list() -> None:
	frappe.throw(
		frappe._("The collection list parameters are invalid.", context="shell.collection"),
		InvalidListQuery,
	)


def read_query() -> SummaryQuery:
	request_params = {
		key: argument for key, argument in frappe.form_dict.items() if key not in FRAMEWORK_PARAMETERS
	}
	try:
		query = SummaryQuery.model_validate(request_params)
	except QueryValidationError:
		invalid_query()
	if bool(query.aggregate) != bool(query.aggregate_field):
		invalid_query()
	return query


def filter_rows(raw_filters: str | None, doctype: str, invalid=invalid_query) -> list[tuple]:
	if raw_filters is None:
		return []
	try:
		filters = json.loads(raw_filters)
	except (ValueError, RecursionError):
		invalid()
	if isinstance(filters, dict):
		filters = [
			[fieldname, *operand] if isinstance(operand, list) else [fieldname, "=", operand]
			for fieldname, operand in filters.items()
		]
	if not isinstance(filters, list) or len(filters) > 100:
		invalid()

	conditions = []
	for condition in filters:
		if not isinstance(condition, list) or len(condition) not in (3, 4):
			invalid()
		if len(condition) == 4 and condition[0] != doctype:
			invalid()
		fieldname, operator, operand = condition[-3:]
		if not isinstance(operator, str) or operator.lower() not in FILTER_OPERATORS:
			invalid()
		operator = operator.lower()
		operands = operand if isinstance(operand, list) else [operand]
		needs_list = operator in {"in", "not in", "between"}
		if (
			needs_list != isinstance(operand, list)
			or len(operands) > 100
			or (needs_list and not operands)
			or (operator == "between" and len(operands) != 2)
			or (operator == "is" and operand not in ("set", "not set"))
			or any(
				not isinstance(entry, (str, int, float, bool, type(None)))
				or (isinstance(entry, float) and not math.isfinite(entry))
				for entry in operands
			)
		):
			invalid()
		conditions.append((fieldname, operator, operand))
	return conditions


def _default_purpose_guard() -> FieldPurposeGuard:
	return field_purpose_guard(
		config_reader=lambda: (getattr(frappe, "conf", None) or {}).get("shell_field_purposes")
	)


def check_readable(
	meta,
	user: str,
	fieldnames: list,
	invalid,
	parenttype: str | None = None,
	*,
	purpose: str = DISPLAY_PURPOSE,
	purpose_guard: FieldPurposeGuard | None = None,
) -> None:
	"""Reject a malformed field name and deny a field the user cannot read for the given purpose.

	A child table takes its read levels from the parent DocType named in parenttype.
	"""
	guard = purpose_guard or _default_purpose_guard()
	guard.validate_purpose(purpose)
	valid_columns = set(meta.get_valid_columns())
	permitted = set(
		get_permitted_fields(
			meta.name, parenttype=parenttype, user=user, permission_type="read", ignore_virtual=True
		)
	)
	masked = {field.fieldname for field in meta.get_masked_fields(parenttype)}
	if user != "Administrator":
		roles = set(frappe.get_roles(user))
		permission_meta = frappe.get_meta(parenttype) if parenttype else meta
		read_levels = {
			permission.permlevel
			for permission in permission_meta.get_permissions()
			if permission.role in roles and permission.read and not permission.if_owner
		}
	else:
		read_levels = None

	for fieldname in fieldnames:
		if (
			not isinstance(fieldname, str)
			or not re.fullmatch(FIELD_PATTERN, fieldname)
			or fieldname not in valid_columns
		):
			invalid()
		field = meta.get_field(fieldname)
		if (
			fieldname not in permitted
			or fieldname in masked
			or (field and field.fieldtype == "Password")
			or (field and field.permlevel and read_levels is not None and field.permlevel not in read_levels)
			or (field is not None and not guard.allows_field(meta.name, field, purpose))
		):
			raise frappe.PermissionError


def check_table_field(parent_meta, user: str, table) -> None:
	"""Deny a table field above the user's read levels on the parent DocType.

	A table field holds no column, so get_permitted_fields never lists it. This repeats the level
	rule of Meta.get_permitted_fieldnames: a shared parent record grants level 0.
	"""
	if user == "Administrator" or not parent_meta.get_permissions():
		return
	levels = set(parent_meta.get_permlevel_access(permission_type="read", user=user))
	if 0 not in levels and frappe.share.get_shared(parent_meta.name, user, rights=["read"], limit=1):
		levels.add(0)
	if table.permlevel not in levels:
		raise frappe.PermissionError


def check_fields(
	meta,
	user: str,
	query: SummaryQuery,
	conditions: list[tuple],
	*,
	purpose_guard: FieldPurposeGuard | None = None,
) -> None:
	requested_fields = [query.group_by, *(item[0] for item in conditions)]
	if query.aggregate_field:
		requested_fields.append(query.aggregate_field)
	check_readable(
		meta,
		user,
		requested_fields,
		invalid_query,
		purpose=DISPLAY_PURPOSE,
		purpose_guard=purpose_guard,
	)
	if query.aggregate_field:
		field = meta.get_field(query.aggregate_field)
		if not field or field.fieldtype not in numeric_fieldtypes:
			invalid_query()


def read_summary(
	query: SummaryQuery,
	user: str,
	view_masker: IdentityViewMasker | None = None,
	*,
	purpose_guard: FieldPurposeGuard | None = None,
) -> dict:
	if not frappe.db.exists("DocType", query.doctype):
		raise frappe.DoesNotExistError
	meta = frappe.get_meta(query.doctype)
	frappe.has_permission(query.doctype, "read", user=user, throw=True)
	if meta.istable or meta.issingle or meta.is_virtual:
		invalid_query()
	conditions = filter_rows(query.filters, query.doctype)
	check_fields(meta, user, query, conditions, purpose_guard=purpose_guard)
	masker = IdentityViewMasker() if view_masker is None else view_masker
	name_masked = masker.name_exposes_masked_view_field(
		query.doctype, getattr(meta, "autoname", None), user
	)
	probed_summary_fields = [query.group_by, *(condition[0] for condition in conditions)]
	if query.aggregate_field:
		probed_summary_fields.append(query.aggregate_field)
	for probed_field in probed_summary_fields:
		if (probed_field == "name" and name_masked) or masker.should_mask_in_view(
			query.doctype, probed_field, user
		):
			raise frappe.PermissionError

	fields = list(dict.fromkeys(field for field in (query.group_by, query.aggregate_field) if field))
	permitted_query = frappe.qb.get_query(
		query.doctype, fields=fields, filters=conditions, ignore_permissions=False, user=user
	)
	# Match native list controller restrictions before collecting statistics.
	controller = get_controller(query.doctype)
	if controller_list := getattr(controller, "get_list", None):
		if restricted_query := controller_list(permitted_query):
			permitted_query = restricted_query

	visible_rows = permitted_query.as_("visible_rows")
	grouping_field = visible_rows[query.group_by]
	group_count = functions.Count("*")
	total_count = AnalyticFunction("SUM", group_count).over()
	grouped_query = (
		frappe.qb.from_(visible_rows)
		.select(grouping_field.as_("value"), group_count.as_("count"), total_count.as_("total_count"))
		.groupby(grouping_field)
		.orderby(grouping_field)
		.limit(query.limit + 1)
	)
	if query.aggregate_field:
		operation = functions.Sum if query.aggregate == "sum" else functions.Avg
		grouped_query = grouped_query.select(operation(visible_rows[query.aggregate_field]).as_("aggregate"))

	groups = grouped_query.run(as_dict=True)
	total = int(groups[0]["total_count"]) if groups else 0
	for group in groups:
		group.pop("total_count")
	return {"groups": groups[: query.limit], "total_count": total, "truncated": len(groups) > query.limit}


def read_list_query() -> ListQuery:
	request_params = {
		key: argument for key, argument in frappe.form_dict.items() if key not in FRAMEWORK_PARAMETERS
	}
	try:
		return ListQuery.model_validate(request_params)
	except QueryValidationError:
		invalid_list()


def list_fields(raw_fields: str | None) -> list[str]:
	if raw_fields is None:
		return ["name"]
	try:
		fields = json.loads(raw_fields)
	except (ValueError, RecursionError):
		invalid_list()
	if not isinstance(fields, list) or not fields or len(fields) > 100:
		invalid_list()
	return fields


def list_order(
	raw_order: str | None, default: str, doctype: str, *, tie_break: str = "name"
) -> tuple[str, list[str], list[tuple[str, str]]]:
	"""Return SQL, all checked fields and the explicit terms. tie_break stops overlapping pages."""
	terms = [default.split()] if raw_order is None else []
	if raw_order is not None:
		parts = [part.strip() for part in raw_order.split(",")]
		matches = [re.fullmatch(ORDER_PATTERN, part, flags=re.IGNORECASE) for part in parts]
		if len(parts) > 5 or not all(matches):
			invalid_list()
		terms = [[match[1], (match[2] or "asc").lower()] for match in matches]
	explicit = [(field, direction) for field, direction in terms] if raw_order else []
	if tie_break not in (fieldname for fieldname, _direction in terms):
		terms.append([tie_break, "asc"])
	clause = ", ".join(f"`tab{doctype}`.`{fieldname}` {direction}" for fieldname, direction in terms)
	return clause, [fieldname for fieldname, _direction in terms], explicit


def child_scope(query: ListQuery, conditions: list[tuple], user: str) -> str:
	"""Return the one parent record whose rows the request reads, after its permission check."""
	parent = query.parent
	if not parent or not frappe.db.exists("DocType", parent):
		invalid_list()
	parent_meta = frappe.get_meta(parent)
	scope = {}
	for fieldname, operator, operand in conditions:
		if fieldname in CHILD_SCOPE and operator == "=" and isinstance(operand, str):
			scope.setdefault(fieldname, set()).add(operand)
	if any(len(scope.get(fieldname, ())) != 1 for fieldname in CHILD_SCOPE):
		invalid_list()
	(parent_name,), (parenttype,), (parentfield,) = (scope[fieldname] for fieldname in CHILD_SCOPE)
	table = parent_meta.get_field(parentfield)
	if (
		parent_meta.istable
		or parenttype != parent
		or not table
		or table.fieldtype not in TABLE_FIELDTYPES
		or table.options != query.doctype
	):
		invalid_list()
	frappe.has_permission(parent, "read", user=user, throw=True)
	check_table_field(parent_meta, user, table)
	# A missing parent record answers like a forbidden one, so a name cannot be probed.
	if not frappe.db.exists(parent, parent_name):
		raise frappe.PermissionError
	frappe.has_permission(parent, "read", doc=parent_name, user=user, throw=True)
	return parent


def read_list(
	query: ListQuery,
	user: str,
	view_masker: IdentityViewMasker | None = None,
	*,
	purpose_guard: FieldPurposeGuard | None = None,
) -> list[dict]:
	"""Read one page of permitted rows; a child table is read only within one parent record."""
	local_ctx = getattr(frappe, "local", None)
	if local_ctx is not None:
		setattr(local_ctx, COUNTED_FLAG, True)
	if not frappe.db.exists("DocType", query.doctype):
		raise frappe.DoesNotExistError
	meta = frappe.get_meta(query.doctype)
	if meta.issingle or meta.is_virtual:
		invalid_list()
	conditions = filter_rows(query.filters, query.doctype, invalid_list)
	trimmed_search = query.search.strip() if isinstance(query.search, str) else ""
	if trimmed_search:
		title_getter = getattr(meta, "get_title_field", None)
		resolved_title = title_getter() if callable(title_getter) else None
		search_column = resolved_title or getattr(meta, "title_field", None) or "name"
		escaped_search = re.sub(r"[\\%_]", r"\\\g<0>", trimmed_search)
		conditions.append((search_column, "like", f"%{escaped_search}%"))
	if meta.istable:
		parent = child_scope(query, conditions, user)
		default_order = "idx asc"
	else:
		if query.parent:
			invalid_list()
		frappe.has_permission(query.doctype, "read", user=user, throw=True)
		# frappe.get_list runs list conditions but not record checks; list_export refuses the same gap.
		from platform_core.shell.list_export import list_rules_cover_record_rules

		if not list_rules_cover_record_rules(
			query.doctype,
			frappe.get_hooks("has_permission") or {},
			frappe.get_hooks("permission_query_conditions") or {},
		):
			raise frappe.PermissionError
		parent = None
		default_order = "creation desc"
	masker = IdentityViewMasker() if view_masker is None else view_masker
	autoname_rule = getattr(meta, "autoname", None)
	name_masked = masker.name_exposes_masked_view_field(query.doctype, autoname_rule, user)
	tie_break = ("idx" if meta.istable else "creation") if name_masked else "name"
	fields = list_fields(query.fields)
	order_by, order_fields, explicit = list_order(
		query.order_by, default_order, query.doctype, tie_break=tie_break
	)
	check_readable(
		meta,
		user,
		[*fields, *(condition[0] for condition in conditions), *order_fields],
		invalid_list,
		parent,
		purpose=DISPLAY_PURPOSE,
		purpose_guard=purpose_guard,
	)
	explicit_order_fields = order_fields if query.order_by is not None else []
	for probed_field in (*(condition[0] for condition in conditions), *explicit_order_fields):
		if (probed_field == "name" and name_masked) or masker.should_mask_in_view(
			query.doctype, probed_field, user
		):
			raise frappe.PermissionError

	# Frappe 16.56 Query._validate_order_by accepts fields and directions, not COLLATE.
	# Keep the database page and its stable tie-break, then sort only explicit terms.
	text_fields = {
		field
		for field, _direction in explicit
		if field in {"name", "owner", "modified_by"}
		or getattr(meta.get_field(field), "fieldtype", None)
		in {"Data", "Link", "Dynamic Link", "Select", "Text", "Small Text", "Long Text", "Text Editor"}
	}
	extra = list(dict.fromkeys(field for field, _direction in explicit if field not in fields)) if text_fields else []
	rows = frappe.get_list(
		query.doctype,
		fields=fields + extra,
		filters=conditions,
		order_by=order_by,
		limit_start=query.limit_start,
		limit_page_length=min(query.limit_page_length, MAX_PAGE_LENGTH),
		parent_doctype=parent,
		user=user,
	)
	if query.limit_start == 0 and not rows and (bool(trimmed_search) or has_list_search_filter(conditions)):
		default_list_search_tracker().record_zero_result(user=user)
	if text_fields and rows:
		language = session_locale.resolve_locale_chain(user, site=frappe).language_tag
		for field, direction in reversed(explicit):

			def sort_key(row, field=field):
				sort_value = row.get(field)
				if field in text_fields and isinstance(sort_value, str):
					sort_value = session_locale.collation_key(sort_value, language)
				return sort_value is not None, sort_value

			rows.sort(key=sort_key, reverse=direction == "desc")
		for row in rows:
			for field in extra:
				row.pop(field, None)
	return [
		masker.mask_row_for_view(query.doctype, row_record, user, autoname=autoname_rule)
		for row_record in rows
	]
