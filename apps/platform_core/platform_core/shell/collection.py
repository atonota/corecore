"""Read grouped summaries from the same permitted rows as the native document list."""

import json
import math
import re
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock
from time import perf_counter
from typing import Annotated, Any, Literal, Protocol

import frappe
from frappe.model import get_permitted_fields, numeric_fieldtypes
from frappe.model.document import get_controller
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic import ValidationError as QueryValidationError
from pypika import Order, functions
from pypika.terms import AnalyticFunction, CustomFunction, Term

from platform_core.collation import ALPHABET_ORDINALS, CIRCUMFLEX_FOLDING, SEARCH_CASE_RULES
from platform_core.locale_chain import parse_language_tag
from platform_core.shell import session_locale
from platform_core.shell.field_purpose import (
	DISPLAY_PURPOSE,
	FieldPurposeGuard,
	field_purpose_guard,
)
from platform_core.shell.list_search_metrics import (
	COUNTED_FLAG,
	ZeroResultSearchTracker,
	active_company_identifier,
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
TEXT_SORT_SYSTEM_COLUMNS = frozenset({"name", "owner", "modified_by"})
TEXT_SORT_FIELDTYPES = frozenset(
	{"Data", "Link", "Dynamic Link", "Select", "Text", "Small Text", "Long Text", "Text Editor"}
)
ALLOWED_SQL_COLLATIONS = frozenset({"utf8mb4_nopad_bin", "utf8mb4_unicode_520_ci"})
OBSERVER_ATTR = "plt_list_page_observer"
DEFAULT_MAX_PAGE_MEASUREMENTS = 256
DEFAULT_COMPANY_BUCKET = "_default"
_NFD_COMPOSITION_PAIRS: tuple[tuple[str, str], ...] = (
	("I\u0307", "\u0130"),
	("c\u0327", "\u00e7"),
	("C\u0327", "\u00c7"),
	("g\u0306", "\u011f"),
	("G\u0306", "\u011e"),
	("o\u0308", "\u00f6"),
	("O\u0308", "\u00d6"),
	("s\u0327", "\u015f"),
	("S\u0327", "\u015e"),
	("u\u0308", "\u00fc"),
	("U\u0308", "\u00dc"),
	("a\u0302", "\u00e2"),
	("A\u0302", "\u00c2"),
	("i\u0302", "\u00ee"),
	("I\u0302", "\u00ce"),
	("u\u0302", "\u00fb"),
	("U\u0302", "\u00db"),
	("a\u0308", "\u00e4"),
	("A\u0308", "\u00c4"),
	("a\u030a", "\u00e5"),
	("A\u030a", "\u00c5"),
)
_SQL_REPLACE = CustomFunction("REPLACE", ["text", "old_part", "new_part"])
_SQL_REGEXP_REPLACE = CustomFunction("REGEXP_REPLACE", ["text", "pattern", "replacement"])
_FALLBACK_OBSERVER: ContextVar[Any] = ContextVar("plt_list_page_observer", default=None)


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


class CollateExpression(Term):
	"""PyPika `COLLATE` wrapper restricted to approved binary and dictionary SQL collations."""

	def __init__(self, term: Term, collation: str) -> None:
		if collation not in ALLOWED_SQL_COLLATIONS:
			raise ValueError(f"Unsupported SQL collation: {collation!r}")
		super().__init__()
		self._term = term
		self._collation = collation

	def get_sql(self, **kwargs: Any) -> str:
		return f"({self._term.get_sql(**kwargs)} COLLATE {self._collation})"


@dataclass(frozen=True, slots=True)
class ListPageMeasurement:
	"""Measured SQL query count, duration, row count and fallback flag of one list page read (CC-P403-C)."""

	query_count: int
	duration_ms: float
	rows_fetched: int
	pre_paginated_locale_order: bool
	post_pagination_fallback: bool = False


class ListPageObserver(Protocol):
	"""Port receiving per-page list query measurements without storing record or user content."""

	def record(self, measurement: ListPageMeasurement) -> None: ...


class ListPageMetricsRecorder:
	"""Bounded, company-isolated recorder for paginated list measurements and denied-sort guardrails."""

	def __init__(
		self,
		*,
		max_samples: int = DEFAULT_MAX_PAGE_MEASUREMENTS,
		company_reader: Callable[[], str] = active_company_identifier,
	) -> None:
		if not isinstance(max_samples, int) or isinstance(max_samples, bool) or max_samples < 1:
			raise ValueError("max_samples must be a positive integer.")
		if not callable(company_reader):
			raise TypeError("company_reader must be callable.")
		self._max_samples = max_samples
		self._company_reader = company_reader
		self._buckets: dict[str, deque[ListPageMeasurement]] = {}
		self._denied_sorts: dict[str, int] = {}
		self._lock = Lock()

	def _bucket_key(self, company: str | None = None) -> str:
		raw_company = self._company_reader() if company is None else company
		cleaned = raw_company.strip() if isinstance(raw_company, str) else ""
		return cleaned or DEFAULT_COMPANY_BUCKET

	def record(self, measurement: ListPageMeasurement) -> None:
		if not isinstance(measurement, ListPageMeasurement):
			raise TypeError("ListPageMetricsRecorder expects a ListPageMeasurement instance.")
		bucket = self._bucket_key()
		with self._lock:
			entries = self._buckets.get(bucket)
			if entries is None:
				entries = deque(maxlen=self._max_samples)
				self._buckets[bucket] = entries
			entries.append(measurement)

	def record_denied_sort(self) -> None:
		"""Count a refused sort request (guardrail counter, OL-07) without storing field or user data."""
		bucket = self._bucket_key()
		with self._lock:
			self._denied_sorts[bucket] = self._denied_sorts.get(bucket, 0) + 1

	@property
	def measurements(self) -> tuple[ListPageMeasurement, ...]:
		return self.measurements_for(self._bucket_key())

	def measurements_for(self, company: str) -> tuple[ListPageMeasurement, ...]:
		bucket = self._bucket_key(company)
		with self._lock:
			return tuple(self._buckets.get(bucket, ()))

	@property
	def denied_sort_count(self) -> int:
		return self.denied_sort_count_for(self._bucket_key())

	def denied_sort_count_for(self, company: str) -> int:
		bucket = self._bucket_key(company)
		with self._lock:
			return int(self._denied_sorts.get(bucket, 0))

	def clear(self, company: str | None = None) -> None:
		with self._lock:
			if company is None:
				self._buckets.clear()
				self._denied_sorts.clear()
			else:
				bucket = self._bucket_key(company)
				self._buckets.pop(bucket, None)
				self._denied_sorts.pop(bucket, None)


_DEFAULT_LIST_PAGE_RECORDER = ListPageMetricsRecorder()


def default_list_page_recorder() -> ListPageMetricsRecorder:
	"""Return the bounded, company-isolated production list page metrics recorder."""
	return _DEFAULT_LIST_PAGE_RECORDER


@contextmanager
def use_list_page_observer(observer: ListPageObserver) -> Iterator[ListPageObserver]:
	"""Bind a `ListPageObserver` to the active request context for the duration of the block."""
	if not callable(getattr(observer, "record", None)):
		raise TypeError("observer must provide a record(measurement) method.")
	local_ctx = getattr(frappe, "local", None)
	token = _FALLBACK_OBSERVER.set(observer)
	had_attr = local_ctx is not None and hasattr(local_ctx, OBSERVER_ATTR)
	previous = getattr(local_ctx, OBSERVER_ATTR, None) if had_attr else None
	if local_ctx is not None:
		setattr(local_ctx, OBSERVER_ATTR, observer)
	try:
		yield observer
	finally:
		_FALLBACK_OBSERVER.reset(token)
		if local_ctx is not None:
			if had_attr:
				setattr(local_ctx, OBSERVER_ATTR, previous)
			elif hasattr(local_ctx, OBSERVER_ATTR):
				delattr(local_ctx, OBSERVER_ATTR)


def _active_list_page_observer(explicit_observer: ListPageObserver | None) -> ListPageObserver:
	if explicit_observer is not None:
		return explicit_observer
	local_ctx = getattr(frappe, "local", None)
	local_dict = getattr(local_ctx, "__dict__", None) if local_ctx is not None else None
	if isinstance(local_dict, dict):
		scoped = local_dict.get(OBSERVER_ATTR)
		if scoped is not None and callable(getattr(scoped, "record", None)):
			return scoped
	fallback_scoped = _FALLBACK_OBSERVER.get()
	return _DEFAULT_LIST_PAGE_RECORDER if fallback_scoped is None else fallback_scoped


def _is_hidden_docfield(docfield: Any) -> bool:
	raw_hidden = getattr(docfield, "hidden", 0)
	return raw_hidden is True or (type(raw_hidden) is int and raw_hidden != 0)


@contextmanager
def _count_executed_queries() -> Iterator[list[int]]:
	"""Measure actual database `sql(...)` executions within a list page read window."""
	counter = [0, 0]
	db = getattr(frappe, "db", None)
	original_sql = getattr(db, "sql", None) if db is not None else None
	if db is not None and callable(original_sql):
		had_instance_sql = hasattr(db, "__dict__") and "sql" in db.__dict__

		def counted_sql(*sql_args: Any, **sql_kwargs: Any) -> Any:
			counter[0] += 1
			return original_sql(*sql_args, **sql_kwargs)

		try:
			db.sql = counted_sql
			counter[1] = 1
		except (AttributeError, TypeError):
			yield counter
			return
		try:
			yield counter
		finally:
			if had_instance_sql:
				db.sql = original_sql
			else:
				try:
					delattr(db, "sql")
				except (AttributeError, TypeError):
					db.sql = original_sql
	else:
		yield counter


def _name_exposes_restricted_sort_field(
	meta: Any,
	user: str,
	parenttype: str | None,
	*,
	purpose_guard: FieldPurposeGuard | None = None,
) -> bool:
	"""True when `autoname` derives `name` from a hidden, masked or unreadable field."""
	_mode, source_fields = session_locale.autoname_source_fields(getattr(meta, "autoname", None))
	if not source_fields:
		return False
	for source_name in source_fields:
		source_field = meta.get_field(source_name)
		if source_field is None or _is_hidden_docfield(source_field):
			return True
		try:
			check_readable(
				meta,
				user,
				[source_name],
				invalid_list,
				parenttype,
				purpose=DISPLAY_PURPOSE,
				purpose_guard=purpose_guard,
			)
		except Exception:
			return True
	return False


class LocaleOrderCompiler(Protocol):
	"""Port compiling locale sort rules into pre-pagination SQL `ORDER BY` expressions."""

	def compile_field_terms(self, column_term: Term, language_tag: str) -> tuple[Term, ...]: ...

	def apply_order(
		self,
		db_query: Any,
		*,
		table: Any,
		explicit: list[tuple[str, str]],
		text_fields: set[str],
		tie_break: str,
		language_tag: str,
	) -> Any: ...


def _resolve_root_language(language_tag: str) -> str:
	parsed = parse_language_tag(language_tag)
	if parsed:
		return parsed[1]
	parsed_extended = session_locale.parse_formatting_locale_tag(language_tag)
	return parsed_extended.language if parsed_extended else ""


class SqlLocaleOrderCompiler:
	"""Compile `platform_core.collation` rules into pre-pagination MariaDB PyPika `ORDER BY` terms."""

	def __init__(
		self,
		*,
		alphabet_ordinals: Mapping[str, str] = ALPHABET_ORDINALS,
		case_rules: Mapping[str, Mapping[str, str]] = SEARCH_CASE_RULES,
		circumflex_folding: Mapping[str, Mapping[str, str]] = CIRCUMFLEX_FOLDING,
	) -> None:
		self._alphabet_ordinals = dict(alphabet_ordinals)
		self._case_rules = {lang: dict(rule) for lang, rule in case_rules.items()}
		self._circumflex_folding = {lang: dict(rule) for lang, rule in circumflex_folding.items()}

	def compile_field_terms(self, column_term: Term, language_tag: str) -> tuple[Term, ...]:
		language = _resolve_root_language(language_tag)
		binary_col: Term = CollateExpression(column_term, "utf8mb4_nopad_bin")
		for decomposed, composed in _NFD_COMPOSITION_PAIRS:
			binary_col = _SQL_REPLACE(binary_col, decomposed, composed)
		if language == "de":
			folded = CollateExpression(
				functions.Lower(_SQL_REPLACE(_SQL_REPLACE(binary_col, "\u00df", "ss"), "\u1e9e", "ss")),
				"utf8mb4_nopad_bin",
			)
			base = CollateExpression(folded, "utf8mb4_unicode_520_ci")
			return (base, folded)
		alphabet = self._alphabet_ordinals.get(language)
		if alphabet:
			folded_expr: Term = binary_col
			for upper_ch, lower_ch in self._case_rules.get(language, {}).items():
				folded_expr = _SQL_REPLACE(folded_expr, upper_ch, lower_ch)
			folded_expr = functions.Lower(
				_SQL_REPLACE(_SQL_REPLACE(folded_expr, "\u00df", "ss"), "\u1e9e", "ss")
			)
			for accented_ch, plain_ch in self._circumflex_folding.get(language, {}).items():
				folded_expr = _SQL_REPLACE(folded_expr, accented_ch, plain_ch)
			# Prefix every codepoint with a PUA sentinel so alphabet ranks never collide with
			# spaces or punctuation and non-alphabet characters preserve exact codepoint order.
			escaped = _SQL_REPLACE(
				_SQL_REPLACE(folded_expr, "\ue000", "\ue002"),
				"\ue001",
				"\ue002",
			)
			tagged: Term = _SQL_REGEXP_REPLACE(escaped, "(?s)(.)", "\ue001\\1")
			for rank, letter in enumerate(alphabet):
				tagged = _SQL_REPLACE(tagged, "\ue001" + letter, "\ue000" + chr(0x0030 + rank))
			return (CollateExpression(tagged, "utf8mb4_nopad_bin"),)
		return (binary_col,)

	def apply_order(
		self,
		db_query: Any,
		*,
		table: Any,
		explicit: list[tuple[str, str]],
		text_fields: set[str],
		tie_break: str,
		language_tag: str,
	) -> Any:
		ordered_query = db_query
		explicit_directions = dict(explicit)
		for fieldname, direction in explicit:
			pypika_order = Order.desc if direction == "desc" else Order.asc
			if fieldname in text_fields:
				for term in self.compile_field_terms(table[fieldname], language_tag):
					ordered_query = ordered_query.orderby(term, order=pypika_order)
			else:
				ordered_query = ordered_query.orderby(table[fieldname], order=pypika_order)

		if tie_break not in explicit_directions:
			tie_term: Term = (
				CollateExpression(table[tie_break], "utf8mb4_nopad_bin")
				if tie_break == "name"
				else table[tie_break]
			)
			ordered_query = ordered_query.orderby(tie_term, order=Order.asc)
		elif tie_break == "name":
			# Distinct primary keys such as `ISIK-1` and `isik-1` share a Turkish collation key;
			# a final binary tie-break keeps page boundaries strictly deterministic.
			tie_order = Order.desc if explicit_directions["name"] == "desc" else Order.asc
			ordered_query = ordered_query.orderby(
				CollateExpression(table["name"], "utf8mb4_nopad_bin"),
				order=tie_order,
			)
		return ordered_query


def _default_locale_tag(user: str) -> str:
	return session_locale.resolve_locale_chain(user, site=frappe).language_tag


def _supports_mariadb_query_builder() -> bool:
	db = getattr(frappe, "db", None)
	qb = getattr(frappe, "qb", None)
	return getattr(db, "db_type", None) == "mariadb" and callable(getattr(qb, "DocType", None))


class CollectionListReader:
	"""Read one permission-checked list page with pre-pagination locale ordering (CC-P403)."""

	def __init__(
		self,
		*,
		view_masker: IdentityViewMasker | None = None,
		purpose_guard: FieldPurposeGuard | None = None,
		search_tracker: ZeroResultSearchTracker | None = None,
		locale_resolver: Callable[[str], str] | None = None,
		order_compiler: LocaleOrderCompiler | None = None,
		observer: ListPageObserver | None = None,
		clock: Callable[[], float] = perf_counter,
	) -> None:
		if locale_resolver is not None and not callable(locale_resolver):
			raise TypeError("CollectionListReader locale_resolver must be callable.")
		if order_compiler is not None and not callable(getattr(order_compiler, "apply_order", None)):
			raise TypeError("CollectionListReader order_compiler must provide apply_order(...).")
		if observer is not None and not callable(getattr(observer, "record", None)):
			raise TypeError("CollectionListReader observer must provide record(measurement).")
		if not callable(clock):
			raise TypeError("CollectionListReader clock must be callable.")
		self._view_masker = view_masker
		self._purpose_guard = purpose_guard
		self._search_tracker = search_tracker
		self._locale_resolver = _default_locale_tag if locale_resolver is None else locale_resolver
		self._order_compiler: LocaleOrderCompiler = (
			SqlLocaleOrderCompiler() if order_compiler is None else order_compiler
		)
		self._observer = observer
		self._clock = clock

	def read(self, query: ListQuery, user: str) -> list[dict]:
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
		masker = IdentityViewMasker() if self._view_masker is None else self._view_masker
		autoname_rule = getattr(meta, "autoname", None)
		name_masked = masker.name_exposes_masked_view_field(query.doctype, autoname_rule, user)
		name_restricted = name_masked or _name_exposes_restricted_sort_field(
			meta,
			user,
			parent,
			purpose_guard=self._purpose_guard,
		)
		tie_break = ("idx" if meta.istable else "creation") if name_restricted else "name"
		fields = list_fields(query.fields)
		order_by, order_fields, explicit = list_order(
			query.order_by, default_order, query.doctype, tie_break=tie_break
		)
		active_observer = _active_list_page_observer(self._observer)
		check_readable(
			meta,
			user,
			[*fields, *(condition[0] for condition in conditions)],
			invalid_list,
			parent,
			purpose=DISPLAY_PURPOSE,
			purpose_guard=self._purpose_guard,
		)
		for probed_filter_field in (condition[0] for condition in conditions):
			if (probed_filter_field == "name" and name_masked) or masker.should_mask_in_view(
				query.doctype, probed_filter_field, user
			):
				raise frappe.PermissionError

		explicit_order_fields = [fieldname for fieldname, _direction in explicit]
		raw_perm_error = getattr(frappe, "PermissionError", PermissionError)
		perm_error_type = (
			raw_perm_error
			if isinstance(raw_perm_error, type) and issubclass(raw_perm_error, BaseException)
			else PermissionError
		)
		try:
			check_readable(
				meta,
				user,
				order_fields,
				invalid_list,
				parent,
				purpose=DISPLAY_PURPOSE,
				purpose_guard=self._purpose_guard,
			)
			for probed_sort_field in explicit_order_fields:
				sort_docfield = meta.get_field(probed_sort_field)
				if (
					(probed_sort_field == "name" and name_restricted)
					or (sort_docfield is not None and _is_hidden_docfield(sort_docfield))
					or masker.should_mask_in_view(query.doctype, probed_sort_field, user)
				):
					raise frappe.PermissionError
		except perm_error_type:
			if query.order_by is not None:
				record_denied = getattr(active_observer, "record_denied_sort", None)
				if callable(record_denied):
					record_denied()
			raise

		text_fields = {
			field
			for field, _direction in explicit
			if field in TEXT_SORT_SYSTEM_COLUMNS
			or getattr(meta.get_field(field), "fieldtype", None) in TEXT_SORT_FIELDTYPES
		}
		page_length = min(query.limit_page_length, MAX_PAGE_LENGTH)

		if text_fields and _supports_mariadb_query_builder():
			language = self._locale_resolver(user)
			started_at = self._clock()
			with _count_executed_queries() as sql_counter:
				db_query = frappe.get_list(
					query.doctype,
					fields=fields,
					filters=conditions,
					order_by=None,
					limit_start=query.limit_start,
					limit_page_length=page_length,
					parent_doctype=parent,
					user=user,
					run=False,
				)
				from_tables = getattr(db_query, "_from", None)
				target_table = from_tables[0] if from_tables else frappe.qb.DocType(query.doctype)
				ordered_query = self._order_compiler.apply_order(
					db_query,
					table=target_table,
					explicit=explicit,
					text_fields=text_fields,
					tie_break=tie_break,
					language_tag=language,
				)
				rows = ordered_query.run(as_dict=True)
				if not sql_counter[1]:
					sql_counter[0] += 1
			duration_ms = max(0.0, (self._clock() - started_at) * 1000.0)
			measured_queries = sql_counter[0]
			pre_paginated = True
			fallback_used = False
		else:
			extra = (
				list(dict.fromkeys(field for field, _direction in explicit if field not in fields))
				if text_fields
				else []
			)
			started_at = self._clock()
			with _count_executed_queries() as sql_counter:
				rows = frappe.get_list(
					query.doctype,
					fields=fields + extra,
					filters=conditions,
					order_by=order_by,
					limit_start=query.limit_start,
					limit_page_length=page_length,
					parent_doctype=parent,
					user=user,
				)
				if not sql_counter[1]:
					sql_counter[0] += 1
			duration_ms = max(0.0, (self._clock() - started_at) * 1000.0)
			measured_queries = sql_counter[0]
			pre_paginated = False
			fallback_used = bool(text_fields)
			if text_fields and rows:
				language = self._locale_resolver(user)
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

		active_observer.record(
			ListPageMeasurement(
				query_count=measured_queries,
				duration_ms=duration_ms,
				rows_fetched=len(rows),
				pre_paginated_locale_order=pre_paginated,
				post_pagination_fallback=fallback_used,
			)
		)
		if (
			query.limit_start == 0
			and not rows
			and (bool(trimmed_search) or has_list_search_filter(conditions))
		):
			tracker = default_list_search_tracker() if self._search_tracker is None else self._search_tracker
			tracker.record_zero_result(user=user)
		return [
			masker.mask_row_for_view(query.doctype, row_record, user, autoname=autoname_rule)
			for row_record in rows
		]


def read_list(
	query: ListQuery,
	user: str,
	view_masker: IdentityViewMasker | None = None,
	*,
	purpose_guard: FieldPurposeGuard | None = None,
	observer: ListPageObserver | None = None,
) -> list[dict]:
	"""Read one page of permitted rows; a child table is read only within one parent record."""
	return CollectionListReader(
		view_masker=view_masker,
		purpose_guard=purpose_guard,
		observer=observer,
	).read(query, user)
