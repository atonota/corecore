# SPDX-License-Identifier: MIT
"""Save a new record or update a record at its latest version, including child table rows.

For an update, the form sends the record's `modified` value as `version`
(`contracts/idempotency.md`, section 7). `update_with_version` locks the record, checks the write
right and compares the versions across the parent record and its child rows. An old form changes
nothing; the member is told to open the latest version. Changes are never merged.

For a new record, both `name` and `version` are omitted (or `null`). The server checks field write
rights and masks first, then checks the `create` right and inserts the parent record together with
its child rows in sequence (CC-P378).

Child table rows are separated into row additions (rows without `name`), row updates (rows whose
`name` belongs to the locked parent record and table field, updating only the submitted writable
fields) and row deletions (existing rows of that parent record and table field omitted from the
submitted list). Referencing a row `name` on a new record or a row `name` from another record or
table is refused and changes nothing (CC-P378).

The form may also send the `schema_version` of the shared schema it was built from (CC-85). The
server compares it with the current field definition before anything else. A form from an old
definition saves nothing. The reply asks the member to refresh the form and returns the typed
values, so the refreshed form loses no field.
"""

import inspect
import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import frappe
from frappe.model import NO_VALUE_FIELDS, get_permitted_fields

from platform_core import version_check as _version_check
from platform_core.audit_history import refuse_audit_history_update
from platform_core.sdk.grapheme import GraphemeSegmenter, grapheme_length
from platform_core.shell import number_bounds
from platform_core.shell.error_response import ErrorResponseService, error_response_service
from platform_core.shell.schema_version import schema_version
from platform_core.shell.session_locale import IdentityViewMasker
from platform_core.shell.text_normalization import RecordTextNormalizer
from platform_core.version_check import update_with_version

_RESOLVED_CONFLICT_ERROR = getattr(_version_check, "VersionConflictError", None)
if isinstance(_RESOLVED_CONFLICT_ERROR, type) and issubclass(_RESOLVED_CONFLICT_ERROR, BaseException):
	VersionConflictError = _RESOLVED_CONFLICT_ERROR
else:
	_CONFLICT_BASE = getattr(frappe, "TimestampMismatchError", frappe.ValidationError)

	class VersionConflictError(_CONFLICT_BASE):  # type: ignore[no-redef, valid-type, misc]
		http_status_code = 409

FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_NAME_LENGTH = 140
MAX_VERSION_LENGTH = 32
MAX_SCHEMA_VERSION_LENGTH = 64
MAX_VALUES = 100
MAX_CHILD_ROWS = 500
MAX_VALUES_BYTES = 65_536
TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}
CHILD_ROW_META_KEYS = frozenset({"name", "idx", "version"})
SCALAR_TYPES = (str, int, float, bool, type(None))
PROVINCE_DISTRICT_PAIRS = (("province", "district"), ("state", "custom_trl_district"))
COUNTRY_FIELDS = ("country", "billing_country")
TURKISH_COUNTRY_VALUES = frozenset({"Türkiye", "Turkey", "TR"})
PLAIN_ADDRESS_FIELDTYPES = frozenset({"Data", "Select", "Autocomplete", "Link"})


class InvalidSaveRequest(frappe.ValidationError):
	http_status_code = 400


class SchemaVersionConflict(frappe.ValidationError):
	"""The field definition changed after the form was built."""

	http_status_code = 409


def invalid() -> None:
	frappe.throw(
		frappe._("The record save parameters are invalid.", context="shell.record_edit"),
		InvalidSaveRequest,
	)


def short_text(parameter: object, limit: int) -> str:
	if (
		not isinstance(parameter, str)
		or not parameter.strip()
		or len(parameter) > limit * 8
		or grapheme_length(parameter) > limit
	):
		invalid()
	return parameter.strip()


def _validate_child_row_mapping(raw_row: object) -> dict[str, Any]:
	if not isinstance(raw_row, dict) or not raw_row or len(raw_row) > MAX_VALUES:
		invalid()
	cleaned_row: dict[str, Any] = {}
	for fieldname, cell_entry in raw_row.items():
		if (
			not isinstance(fieldname, str)
			or len(fieldname) > MAX_NAME_LENGTH
			or not FIELD_PATTERN.fullmatch(fieldname)
		):
			invalid()
		if not isinstance(cell_entry, SCALAR_TYPES):
			invalid()
		cleaned_row[fieldname] = cell_entry
	return cleaned_row


def read_values(raw: object, *, allow_tables: bool = False) -> dict[str, Any]:
	"""The form values arrive as a JSON object, or as its text in a form-encoded request."""
	if isinstance(raw, str):
		if len(raw) > MAX_VALUES_BYTES or len(raw.encode("utf-8", errors="replace")) > MAX_VALUES_BYTES:
			invalid()
		try:
			raw = json.loads(raw)
		except (ValueError, RecursionError):
			invalid()
	if not isinstance(raw, dict) or not raw or len(raw) > MAX_VALUES:
		invalid()
	parsed_entries: dict[str, Any] = {}
	for fieldname, field_value in raw.items():
		if (
			not isinstance(fieldname, str)
			or len(fieldname) > MAX_NAME_LENGTH
			or not FIELD_PATTERN.fullmatch(fieldname)
		):
			invalid()
		if isinstance(field_value, SCALAR_TYPES):
			parsed_entries[fieldname] = field_value
		elif allow_tables and isinstance(field_value, list):
			if len(field_value) > MAX_CHILD_ROWS:
				invalid()
			parsed_entries[fieldname] = [_validate_child_row_mapping(raw_row) for raw_row in field_value]
		else:
			invalid()
	# JSON requests arrive already decoded. Bound the UTF-8 object representation too.
	try:
		encoded = json.dumps(
			parsed_entries, ensure_ascii=False, separators=(",", ":"), allow_nan=False
		).encode()
	except ValueError:
		invalid()
	if len(encoded) > MAX_VALUES_BYTES:
		invalid()
	return parsed_entries


def check_schema_version(
	doctype: str,
	name: str | None,
	user: str,
	sent: str,
	values: dict[str, Any],
) -> None:
	"""Refuse a form built from an old field definition. Only a reader learns the new version."""
	meta = frappe.get_meta(doctype)
	if meta.istable:
		invalid()
	current = schema_version(meta)
	if sent == current:
		return
	if not frappe.has_permission(doctype, "read", user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	frappe.local.response["schema_conflict"] = {
		"code": SchemaVersionConflict.__name__,
		"doctype": doctype,
		"name": name,
		"current_schema_version": current,
		"values": values,
	}
	frappe.throw(
		frappe._(
			"The form changed after you opened it. Refresh the form. Your entries are kept.",
			context="shell.record_edit",
		),
		SchemaVersionConflict,
	)


def _masked_fieldnames(
	meta: Any,
	parenttype: str | None = None,
	*,
	user: str | None = None,
	runtime: Any | None = None,
) -> set[str]:
	if user == "Administrator":
		return set()
	active_runtime = frappe if runtime is None else runtime
	session_obj = getattr(active_runtime, "session", None)
	session_user = getattr(session_obj, "user", None)
	level_reader = getattr(meta, "get_permlevel_access", None)
	if user is not None and session_user is not None and user != session_user and callable(level_reader):
		unmask_levels = set(level_reader("mask", parenttype=parenttype, user=user))
		return {
			field.fieldname
			for field in getattr(meta, "fields", ())
			if field.get("mask") and int(getattr(field, "permlevel", 0) or 0) not in unmask_levels
		}
	getter = getattr(meta, "get_masked_fields", None)
	if not callable(getter):
		return set()
	if parenttype is None:
		masked_defs = getter()
	else:
		try:
			masked_defs = getter(parenttype)
		except TypeError:
			masked_defs = getter()
	return {field.fieldname for field in (masked_defs or ())}


def writable_fields(
	meta: Any,
	doctype: str,
	user: str,
	*,
	parenttype: str | None = None,
	permitted_reader: Callable[..., Iterable[str]] | None = None,
	runtime: Any | None = None,
) -> set[str]:
	"""Resolve on the server the fields this member may write (CC-83, CC-P378).

	Frappe lists the fields by permission level. A masked field that the member cannot unmask is
	also protected: the member reads only its mask, so the form cannot change it. The metadata
	reply leaves the same fields out of `writable` (`shell/metadata.visible_schema`).
	"""
	reader = get_permitted_fields if permitted_reader is None else permitted_reader
	if parenttype is None:
		permitted = set(reader(doctype, user=user, permission_type="write", ignore_virtual=True))
	else:
		permitted = set(
			reader(
				doctype,
				parenttype=parenttype,
				user=user,
				permission_type="write",
				ignore_virtual=True,
			)
		)
	return permitted - _masked_fieldnames(meta, parenttype, user=user, runtime=runtime)


@dataclass(frozen=True, slots=True)
class SubmittedChildRow:
	"""One parsed child table row submitted with a record save request."""

	row_name: str | None
	row_version: str | None
	fields: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ParsedSaveRequest:
	"""Validated envelope for creating a new record or updating an existing record."""

	doctype: str
	record_name: str | None
	record_version: str | None
	schema_token: str | None
	raw_values: dict[str, Any]

	@property
	def creating(self) -> bool:
		return self.record_name is None


@dataclass(frozen=True, slots=True)
class AuthorizedValues:
	"""Write-checked parent plain values and child table rows ready for normalization."""

	plain_values: dict[str, Any]
	table_rows: dict[str, tuple[SubmittedChildRow, ...]]


@dataclass(frozen=True, slots=True)
class ChildRowAddition:
	"""Operation adding a brand-new child row at a 1-based position."""

	position: int
	fields: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ChildRowUpdate:
	"""Operation updating only the submitted writable fields of an owned child row."""

	row_name: str
	position: int
	fields: dict[str, Any]
	target_row: Any


@dataclass(frozen=True, slots=True)
class ChildRowDeletion:
	"""Operation removing an owned child row omitted from the submitted table rows."""

	row_name: str
	target_row: Any


@dataclass(frozen=True, slots=True)
class ChildTablePlan:
	"""Separated add, update and delete operations for one child table field."""

	fieldname: str
	child_doctype: str
	additions: tuple[ChildRowAddition, ...]
	updates: tuple[ChildRowUpdate, ...]
	deletions: tuple[ChildRowDeletion, ...]
	ordered_operations: tuple[ChildRowAddition | ChildRowUpdate, ...]


def _parse_child_row(raw_row: Mapping[str, Any], *, creating: bool) -> SubmittedChildRow:
	raw_row_name = raw_row.get("name")
	if raw_row_name in (None, ""):
		row_name = None
	else:
		row_name = short_text(raw_row_name, MAX_NAME_LENGTH)
	if creating and row_name is not None:
		invalid()

	raw_row_version = raw_row.get("version")
	if raw_row_version in (None, ""):
		row_version = None
	else:
		if row_name is None:
			invalid()
		row_version = short_text(raw_row_version, MAX_VERSION_LENGTH)

	if "idx" in raw_row and raw_row["idx"] is not None:
		raw_idx = raw_row["idx"]
		if type(raw_idx) is not int or raw_idx < 1 or raw_idx > MAX_CHILD_ROWS:
			invalid()

	row_fields = {
		fieldname: cell_entry
		for fieldname, cell_entry in raw_row.items()
		if fieldname not in CHILD_ROW_META_KEYS
	}
	if row_name is None and not row_fields:
		invalid()
	return SubmittedChildRow(row_name=row_name, row_version=row_version, fields=row_fields)


class RecordSaveRequestReader:
	"""Parse `form_dict` into a new-record or versioned-edit save request."""

	def __init__(self, *, runtime: Any | None = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def read(self) -> ParsedSaveRequest:
		active_runtime = self._active_runtime()
		form = active_runtime.form_dict
		if not isinstance(form, Mapping):
			invalid()
		doctype = short_text(form.get("doctype"), MAX_NAME_LENGTH)
		raw_name = form.get("name")
		raw_version = form.get("version")
		name_absent = raw_name in (None, "")
		version_absent = raw_version in (None, "")
		if name_absent != version_absent:
			invalid()
		if name_absent:
			record_name = None
			record_version = None
		else:
			record_name = short_text(raw_name, MAX_NAME_LENGTH)
			record_version = short_text(raw_version, MAX_VERSION_LENGTH)
		raw_schema = form.get("schema_version")
		schema_token = (
			short_text(raw_schema, MAX_SCHEMA_VERSION_LENGTH) if raw_schema is not None else None
		)
		raw_values = read_values(form.get("values"), allow_tables=True)
		return ParsedSaveRequest(
			doctype=doctype,
			record_name=record_name,
			record_version=record_version,
			schema_token=schema_token,
			raw_values=raw_values,
		)


class RecordWriteAuthorizer:
	"""Authorize parent plain fields, parent table fields, child row fields, masks and bounds."""

	def __init__(
		self,
		*,
		runtime: Any | None = None,
		permitted_reader: Callable[..., Iterable[str]] | None = None,
		view_masker: IdentityViewMasker | None = None,
		bounds_checker: Callable[[Any, object], None] | None = None,
	) -> None:
		if permitted_reader is not None and not callable(permitted_reader):
			raise TypeError("RecordWriteAuthorizer requires a callable permitted_reader.")
		if bounds_checker is not None and not callable(bounds_checker):
			raise TypeError("RecordWriteAuthorizer requires a callable bounds_checker.")
		self._runtime = runtime
		self._permitted_reader = permitted_reader
		self._view_masker = view_masker
		self._bounds_checker = bounds_checker

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def _active_permitted_reader(self) -> Callable[..., Iterable[str]]:
		return get_permitted_fields if self._permitted_reader is None else self._permitted_reader

	def _active_masker(self) -> IdentityViewMasker:
		return IdentityViewMasker() if self._view_masker is None else self._view_masker

	def _active_bounds_checker(self) -> Callable[[Any, object], None]:
		return number_bounds.check_value if self._bounds_checker is None else self._bounds_checker

	def _deny_field(self) -> None:
		active_runtime = self._active_runtime()
		active_runtime.throw(
			active_runtime._("You cannot change one of these fields.", context="shell.record_edit"),
			active_runtime.PermissionError,
		)

	def _is_table_field_writable(
		self,
		parent_meta: Any,
		table_field: Any,
		user: str,
		parent_writable: set[str],
		masker: IdentityViewMasker,
	) -> bool:
		active_runtime = self._active_runtime()
		fieldname = table_field.fieldname
		if fieldname in _masked_fieldnames(parent_meta, user=user, runtime=active_runtime):
			return False
		if fieldname in masker.masked_fields_for_view(parent_meta.name, (fieldname,), user):
			return False
		if fieldname in parent_writable:
			return True
		if user == "Administrator":
			return True
		level_reader = getattr(parent_meta, "get_permlevel_access", None)
		if not callable(level_reader):
			return False
		perms_reader = getattr(parent_meta, "get_permissions", None)
		if callable(perms_reader) and not perms_reader():
			return True
		write_levels = set(level_reader(permission_type="write", user=user))
		if 0 not in write_levels:
			share_module = getattr(active_runtime, "share", None)
			get_shared = getattr(share_module, "get_shared", None)
			if callable(get_shared) and get_shared(
				parent_meta.name, user, rights=["write"], limit=1
			):
				write_levels.add(0)
		return int(getattr(table_field, "permlevel", 0) or 0) in write_levels

	def authorize(
		self,
		doctype: str,
		user: str,
		values: Mapping[str, Any],
		*,
		creating: bool = False,
	) -> AuthorizedValues:
		active_runtime = self._active_runtime()
		meta = active_runtime.get_meta(doctype)
		if meta.istable or (creating and getattr(meta, "issingle", 0)):
			invalid()
		masker = self._active_masker()
		reader = self._active_permitted_reader()
		bounds = self._active_bounds_checker()

		plain_values: dict[str, Any] = {}
		table_fields_by_name: dict[str, tuple[Any, Any, tuple[SubmittedChildRow, ...]]] = {}

		for fieldname, raw_entry in values.items():
			field = meta.get_field(fieldname)
			if not field or field.read_only or field.fieldtype == "Read Only":
				invalid()
			if field.fieldtype in TABLE_FIELDTYPES:
				if not isinstance(raw_entry, list) or len(raw_entry) > MAX_CHILD_ROWS:
					invalid()
				child_doctype = getattr(field, "options", None) or field.get("options")
				if not isinstance(child_doctype, str) or not child_doctype.strip():
					invalid()
				child_meta = active_runtime.get_meta(child_doctype)
				if child_meta is None or not getattr(child_meta, "istable", 0):
					invalid()
				seen_row_names: set[str] = set()
				parsed_rows: list[SubmittedChildRow] = []
				for raw_row in raw_entry:
					checked_mapping = _validate_child_row_mapping(raw_row)
					parsed_row = _parse_child_row(checked_mapping, creating=creating)
					if parsed_row.row_name is not None:
						if parsed_row.row_name in seen_row_names:
							invalid()
						seen_row_names.add(parsed_row.row_name)
					for child_fieldname, child_cell in parsed_row.fields.items():
						child_field = child_meta.get_field(child_fieldname)
						if (
							not child_field
							or child_field.read_only
							or child_field.fieldtype == "Read Only"
							or child_field.fieldtype in TABLE_FIELDTYPES
							or child_field.fieldtype in NO_VALUE_FIELDS
						):
							invalid()
						if masker.rule_for(
							child_meta.name, child_fieldname
						) is not None and masker.is_masked_placeholder(child_cell):
							invalid()
					parsed_rows.append(parsed_row)
				table_fields_by_name[fieldname] = (field, child_meta, tuple(parsed_rows))
				continue

			if field.fieldtype in NO_VALUE_FIELDS or isinstance(raw_entry, list) or not isinstance(
				raw_entry, SCALAR_TYPES
			):
				invalid()
			if masker.rule_for(doctype, fieldname) is not None and masker.is_masked_placeholder(raw_entry):
				invalid()
			plain_values[fieldname] = raw_entry

		parent_writable = writable_fields(
			meta,
			doctype,
			user,
			permitted_reader=reader,
			runtime=active_runtime,
		)
		if plain_values:
			allowed_plain = parent_writable - masker.masked_fields_for_view(
				doctype, plain_values.keys(), user
			)
			if not allowed_plain.issuperset(plain_values):
				self._deny_field()

		authorized_tables: dict[str, tuple[SubmittedChildRow, ...]] = {}
		for table_fieldname, (table_field, child_meta, parsed_rows) in table_fields_by_name.items():
			if not self._is_table_field_writable(meta, table_field, user, parent_writable, masker):
				self._deny_field()
			submitted_child_fields = {
				child_fieldname for parsed_row in parsed_rows for child_fieldname in parsed_row.fields
			}
			if submitted_child_fields:
				child_writable = writable_fields(
					child_meta,
					child_meta.name,
					user,
					parenttype=doctype,
					permitted_reader=reader,
					runtime=active_runtime,
				)
				child_writable -= masker.masked_fields_for_view(
					child_meta.name, submitted_child_fields, user
				)
				if not child_writable.issuperset(submitted_child_fields):
					self._deny_field()
			authorized_tables[table_fieldname] = parsed_rows

		# CC-80: after the write check, so the limits of a field the member cannot change stay hidden.
		for fieldname, field_entry in plain_values.items():
			bounds(meta.get_field(fieldname), field_entry)
		for _table_fieldname, (_table_field, child_meta, parsed_rows) in table_fields_by_name.items():
			for parsed_row in parsed_rows:
				for child_fieldname, child_cell in parsed_row.fields.items():
					bounds(child_meta.get_field(child_fieldname), child_cell)

		return AuthorizedValues(plain_values=plain_values, table_rows=authorized_tables)


def check_writable(
	doctype: str,
	user: str,
	values: dict[str, Any],
	view_masker: IdentityViewMasker | None = None,
	*,
	creating: bool = False,
) -> None:
	"""Allow only writable plain fields and writable child table rows of this DocType."""
	RecordWriteAuthorizer(view_masker=view_masker).authorize(
		doctype,
		user,
		values,
		creating=creating,
	)


class ChildRowVersionGuard:
	"""Check version conflicts across both the parent record and its child table rows."""

	def __init__(self, *, runtime: Any | None = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	@staticmethod
	def _collect_children(meta: Any, doc: Any) -> list[Any]:
		get_children = getattr(doc, "get_all_children", None)
		if callable(get_children):
			return list(get_children() or ())
		collected: list[Any] = []
		doc_getter = getattr(doc, "get", None)
		for field in getattr(meta, "fields", ()):
			if getattr(field, "fieldtype", None) in TABLE_FIELDTYPES:
				rows = (
					doc_getter(field.fieldname)
					if callable(doc_getter)
					else getattr(doc, field.fieldname, None)
				)
				if rows:
					collected.extend(rows)
		return collected

	def effective_version(self, meta: Any, doc: Any) -> str:
		latest = str(doc.modified)
		for child_row in self._collect_children(meta, doc):
			row_modified = getattr(child_row, "modified", None)
			if row_modified is not None:
				row_stamp = str(row_modified)
				if row_stamp > latest:
					latest = row_stamp
		return latest

	def raise_conflict(self, doc: Any, current_version: str, message: str) -> None:
		active_runtime = self._active_runtime()
		local_ctx = getattr(active_runtime, "local", None)
		response_map = getattr(local_ctx, "response", None)
		if isinstance(response_map, dict):
			response_map["conflict"] = {
				"code": VersionConflictError.__name__,
				"doctype": doc.doctype,
				"name": doc.name,
				"current_version": current_version,
			}
		active_runtime.throw(message, VersionConflictError)

	def verify_document(self, meta: Any, doc: Any, sent_version: str, message: str) -> str:
		current_version = self.effective_version(meta, doc)
		if sent_version != current_version:
			self.raise_conflict(doc, current_version, message)
		return current_version

	def verify_row(
		self,
		doc: Any,
		existing_row: Any,
		sent_row_version: str | None,
		current_document_version: str,
		message: str,
	) -> None:
		if sent_row_version is None:
			return
		row_modified = getattr(existing_row, "modified", None)
		expected_row_version = str(doc.modified) if row_modified is None else str(row_modified)
		if sent_row_version != expected_row_version:
			conflict_version = max(current_document_version, expected_row_version)
			self.raise_conflict(doc, conflict_version, message)


class ChildTablePlanner:
	"""Separate child table submissions into explicit row additions, updates and deletions."""

	def __init__(self, *, version_guard: ChildRowVersionGuard | None = None) -> None:
		self._version_guard = ChildRowVersionGuard() if version_guard is None else version_guard

	def plan_for_create(
		self,
		meta: Any,
		table_rows: Mapping[str, Sequence[SubmittedChildRow]],
	) -> tuple[ChildTablePlan, ...]:
		plans: list[ChildTablePlan] = []
		for fieldname, submitted_rows in table_rows.items():
			table_field = meta.get_field(fieldname)
			child_doctype = getattr(table_field, "options", None) or table_field.get("options")
			additions: list[ChildRowAddition] = []
			for position, submitted_row in enumerate(submitted_rows, start=1):
				if submitted_row.row_name is not None or submitted_row.row_version is not None:
					invalid()
				additions.append(
					ChildRowAddition(position=position, fields=dict(submitted_row.fields))
				)
			ordered = tuple(additions)
			plans.append(
				ChildTablePlan(
					fieldname=fieldname,
					child_doctype=str(child_doctype),
					additions=ordered,
					updates=(),
					deletions=(),
					ordered_operations=ordered,
				)
			)
		return tuple(plans)

	@staticmethod
	def _owned_rows_by_name(doc: Any, fieldname: str) -> dict[str, Any]:
		doc_getter = getattr(doc, "get", None)
		current_rows = list(
			(doc_getter(fieldname) if callable(doc_getter) else getattr(doc, fieldname, None)) or ()
		)
		owned: dict[str, Any] = {}
		for existing_row in current_rows:
			existing_name = getattr(existing_row, "name", None)
			if not isinstance(existing_name, str) or not existing_name:
				invalid()
			row_parent = getattr(existing_row, "parent", doc.name)
			row_parenttype = getattr(existing_row, "parenttype", doc.doctype)
			row_parentfield = getattr(existing_row, "parentfield", fieldname)
			if (row_parent, row_parenttype, row_parentfield) != (doc.name, doc.doctype, fieldname):
				invalid()
			owned[existing_name] = existing_row
		return owned

	def plan_for_update(
		self,
		meta: Any,
		doc: Any,
		sent_version: str,
		table_rows: Mapping[str, Sequence[SubmittedChildRow]],
		conflict_message: str,
	) -> tuple[ChildTablePlan, ...]:
		current_version = self._version_guard.verify_document(meta, doc, sent_version, conflict_message)
		plans: list[ChildTablePlan] = []
		for fieldname, submitted_rows in table_rows.items():
			table_field = meta.get_field(fieldname)
			child_doctype = getattr(table_field, "options", None) or table_field.get("options")
			owned_by_name = self._owned_rows_by_name(doc, fieldname)
			additions: list[ChildRowAddition] = []
			updates: list[ChildRowUpdate] = []
			ordered_operations: list[ChildRowAddition | ChildRowUpdate] = []
			retained_names: set[str] = set()

			for position, submitted_row in enumerate(submitted_rows, start=1):
				if submitted_row.row_name is None:
					addition = ChildRowAddition(position=position, fields=dict(submitted_row.fields))
					additions.append(addition)
					ordered_operations.append(addition)
					continue
				if submitted_row.row_name in retained_names:
					invalid()
				existing_row = owned_by_name.get(submitted_row.row_name)
				if existing_row is None:
					invalid()
				self._version_guard.verify_row(
					doc,
					existing_row,
					submitted_row.row_version,
					current_version,
					conflict_message,
				)
				retained_names.add(submitted_row.row_name)
				update_op = ChildRowUpdate(
					row_name=submitted_row.row_name,
					position=position,
					fields=dict(submitted_row.fields),
					target_row=existing_row,
				)
				updates.append(update_op)
				ordered_operations.append(update_op)

			deletions = tuple(
				ChildRowDeletion(row_name=existing_name, target_row=existing_row)
				for existing_name, existing_row in owned_by_name.items()
				if existing_name not in retained_names
			)
			plans.append(
				ChildTablePlan(
					fieldname=fieldname,
					child_doctype=str(child_doctype),
					additions=tuple(additions),
					updates=tuple(updates),
					deletions=deletions,
					ordered_operations=tuple(ordered_operations),
				)
			)
		return tuple(plans)


class _FallbackChildRow:
	"""Minimal child row carrier used only when a test double omits `Document.append`."""

	def __init__(
		self,
		doctype: str,
		*,
		parent: str | None,
		parenttype: str | None,
		parentfield: str,
		fields: Mapping[str, Any],
	) -> None:
		self.doctype = doctype
		self.name = None
		self.parent = parent
		self.parenttype = parenttype
		self.parentfield = parentfield
		self.idx = 0
		self.__islocal = 1
		for field_key, cell_entry in fields.items():
			setattr(self, field_key, cell_entry)

	def get(self, key: str, default=None):
		if key == "__islocal":
			return self.__islocal
		return getattr(self, key, default)

	def set(self, key: str, cell_entry: Any) -> None:
		setattr(self, key, cell_entry)


class ChildTableApplier:
	"""Apply separated child row deletions, updates and additions in sequence."""

	def __init__(self, *, length_guard: "RecordGraphemeLengthGuard | None" = None) -> None:
		self._length_guard = length_guard

	@staticmethod
	def delete_rows(current_rows: Sequence[Any], deletions: Sequence[ChildRowDeletion]) -> list[Any]:
		deleted_names = {deletion.row_name for deletion in deletions}
		return [row for row in current_rows if getattr(row, "name", None) not in deleted_names]

	def update_row(self, update_op: ChildRowUpdate) -> Any:
		target_row = update_op.target_row
		setter = getattr(target_row, "set", None)
		for field_key, cell_entry in update_op.fields.items():
			if callable(setter):
				setter(field_key, cell_entry)
			else:
				setattr(target_row, field_key, cell_entry)
		target_row.idx = update_op.position
		if self._length_guard is not None:
			self._length_guard.install(target_row)
		return target_row

	def add_row(
		self,
		doc: Any,
		fieldname: str,
		child_doctype: str,
		addition: ChildRowAddition,
	) -> Any:
		row_payload = dict(addition.fields)
		appender = getattr(doc, "append", None)
		if callable(appender):
			created_row = appender(fieldname, row_payload)
		else:
			created_row = _FallbackChildRow(
				child_doctype,
				parent=getattr(doc, "name", None),
				parenttype=getattr(doc, "doctype", None),
				parentfield=fieldname,
				fields=row_payload,
			)
		created_row.idx = addition.position
		if self._length_guard is not None:
			self._length_guard.install(created_row)
		return created_row

	@staticmethod
	def _assign_table(doc: Any, fieldname: str, ordered_rows: list[Any]) -> None:
		for position, child_row in enumerate(ordered_rows, start=1):
			child_row.idx = position
		setter = getattr(doc, "set", None)
		if callable(setter):
			setter(fieldname, ordered_rows)
		else:
			setattr(doc, fieldname, list(ordered_rows))
		doc_getter = getattr(doc, "get", None)
		stored_rows = (
			doc_getter(fieldname) if callable(doc_getter) else getattr(doc, fieldname, ordered_rows)
		)
		for position, child_row in enumerate(stored_rows or (), start=1):
			child_row.idx = position

	def apply(self, doc: Any, plans: Sequence[ChildTablePlan]) -> None:
		doc_getter = getattr(doc, "get", None)
		for plan in plans:
			current_rows = list(
				(doc_getter(plan.fieldname) if callable(doc_getter) else getattr(doc, plan.fieldname, None))
				or ()
			)
			surviving_rows = self.delete_rows(current_rows, plan.deletions)
			if plan.deletions:
				self._assign_table(doc, plan.fieldname, surviving_rows)
			ordered_rows: list[Any] = []
			for operation in plan.ordered_operations:
				if isinstance(operation, ChildRowUpdate):
					ordered_rows.append(self.update_row(operation))
				else:
					ordered_rows.append(
						self.add_row(doc, plan.fieldname, plan.child_doctype, operation)
					)
			self._assign_table(doc, plan.fieldname, ordered_rows)


def unique_field(
	error: Exception,
	doctype: str,
	name: str | None,
	values: dict[str, Any],
) -> str | None:
	"""Map Frappe's database constraint only to a submitted, write-checked field."""
	if len(error.args) != 3 or error.args[0] != doctype:
		return None
	if name is not None and error.args[1] != name:
		return None
	cause = error.args[2]
	constraint = getattr(getattr(cause, "diag", None), "constraint_name", None)
	if constraint:
		fieldname = constraint.removeprefix("unique_")
	else:
		# MariaDB reports the index at the end, after the (untrusted) duplicate value.
		if not isinstance(cause, Exception) or len(cause.args) != 2 or cause.args[0] != 1062:
			return None
		match = re.search(r"for key '(?:[^']+\.)?([A-Za-z_][A-Za-z0-9_]*)'$", str(cause.args[1]))
		if not match:
			return None
		fieldname = match[1]
	if (
		fieldname in values
		and not isinstance(values[fieldname], list)
		and frappe.get_meta(doctype).get_field(fieldname).get("unique")
	):
		return fieldname
	return None


def _clean_optional_place(raw_place: object) -> str:
	if raw_place is None:
		return ""
	if not isinstance(raw_place, str):
		invalid()
	return unicodedata.normalize("NFC", raw_place.strip())


class RecordProvinceDistrictLinker:
	"""Keep linked province and district fields consistent on versioned record saves (CC-161)."""

	def __init__(self, district_selector=None) -> None:
		if district_selector is not None and (
			not callable(getattr(district_selector, "change_province", None))
			or not callable(getattr(district_selector, "select_district", None))
			or not callable(getattr(district_selector, "is_catalogue_active", None))
		):
			raise TypeError(
				"RecordProvinceDistrictLinker needs a district_selector with change_province(), "
				"select_district() and is_catalogue_active() methods."
			)
		self._district_selector = district_selector

	def _selector(self):
		if self._district_selector is None:
			from platform_core.shell.session_locale import ProvinceDistrictSelector

			self._district_selector = ProvinceDistrictSelector()
		return self._district_selector

	@staticmethod
	def linked_pair(meta, field_values: Mapping[str, Any]) -> tuple[str, str] | None:
		for province_field, district_field in PROVINCE_DISTRICT_PAIRS:
			province_meta = meta.get_field(province_field)
			district_meta = meta.get_field(district_field)
			if (
				province_meta
				and district_meta
				and getattr(province_meta, "fieldtype", None) in PLAIN_ADDRESS_FIELDTYPES
				and getattr(district_meta, "fieldtype", None) in PLAIN_ADDRESS_FIELDTYPES
			):
				touched = {province_field, district_field, *COUNTRY_FIELDS}
				if touched.intersection(field_values):
					return province_field, district_field
				return None
		return None

	def prepare(self, meta, doc, user: str, field_values: dict[str, Any]) -> dict[str, Any]:
		pair = self.linked_pair(meta, field_values)
		if pair is None:
			return field_values
		from platform_core.shell.session_locale import ProvinceDistrictState, fold_search_text

		province_field, district_field = pair
		for country_fieldname in COUNTRY_FIELDS:
			if not meta.get_field(country_fieldname):
				continue
			raw_country = (
				field_values[country_fieldname]
				if country_fieldname in field_values
				else getattr(doc, country_fieldname, None)
			)
			cleaned_country = raw_country.strip() if isinstance(raw_country, str) else ""
			if cleaned_country and cleaned_country not in TURKISH_COUNTRY_VALUES:
				return field_values
			if province_field == "state" and cleaned_country not in TURKISH_COUNTRY_VALUES:
				return field_values

		province_in_request = province_field in field_values
		district_in_request = district_field in field_values
		previous_province = _clean_optional_place(getattr(doc, province_field, None))
		previous_district = _clean_optional_place(getattr(doc, district_field, None))
		next_province = (
			_clean_optional_place(field_values[province_field]) if province_in_request else previous_province
		)
		province_changed = province_in_request and (
			fold_search_text(previous_province, "tr-TR") != fold_search_text(next_province, "tr-TR")
		)
		prepared = dict(field_values)

		if not next_province:
			if district_in_request:
				if _clean_optional_place(field_values[district_field]):
					invalid()
				prepared[district_field] = "" if field_values[district_field] is not None else None
			elif province_changed and previous_district:
				check_writable(meta.name, user, {district_field: ""})
				prepared[district_field] = ""
			if province_in_request:
				prepared[province_field] = "" if field_values[province_field] is not None else None
			return prepared

		selector = self._selector()
		if selector.is_catalogue_active():
			previous_state = ProvinceDistrictState(
				province=previous_province or None,
				districts=(),
				district=previous_district or None,
			)
			loaded_state = selector.change_province(next_province, previous=previous_state, user=user)
			if not loaded_state.districts:
				invalid()
			if province_in_request:
				prepared[province_field] = loaded_state.province
			if district_in_request:
				requested_district = _clean_optional_place(field_values[district_field])
				if not requested_district:
					prepared[district_field] = "" if field_values[district_field] is not None else None
				else:
					try:
						selected_state = selector.select_district(
							loaded_state, requested_district, user=user
						)
					except ValueError:
						invalid()
					prepared[district_field] = selected_state.district
			elif province_changed and previous_district:
				check_writable(meta.name, user, {district_field: ""})
				prepared[district_field] = ""
			return prepared

		if province_in_request:
			prepared[province_field] = next_province
		if province_changed and not district_in_request and previous_district:
			check_writable(meta.name, user, {district_field: ""})
			prepared[district_field] = ""
		return prepared


def is_phone_field(field) -> bool:
	"""True when the DocType field schema marks a phone number."""
	fieldtype = getattr(field, "fieldtype", None)
	options = getattr(field, "options", None)
	return fieldtype == "Phone" or (fieldtype == "Data" and options == "Phone")


class RecordPhoneStandardizer:
	"""Standardize phone fields of a record save into canonical E.164 values (CC-162)."""

	def __init__(self, phone_standardizer=None) -> None:
		if phone_standardizer is not None and not callable(getattr(phone_standardizer, "for_storage", None)):
			raise TypeError("RecordPhoneStandardizer needs a phone_standardizer with a for_storage() method.")
		self._phone_standardizer = phone_standardizer

	def _standardizer(self):
		if self._phone_standardizer is None:
			from platform_core.shell.session_locale import PhoneStandardizer

			self._phone_standardizer = PhoneStandardizer()
		return self._phone_standardizer

	def prepare(self, meta, user: str, field_values: dict[str, Any]) -> dict[str, Any]:
		prepared = dict(field_values)
		for fieldname, raw_entry in field_values.items():
			field = meta.get_field(fieldname)
			if not field or not is_phone_field(field):
				continue
			if raw_entry is None:
				continue
			if isinstance(raw_entry, str) and not raw_entry.strip():
				prepared[fieldname] = ""
				continue
			try:
				prepared[fieldname] = self._standardizer().for_storage(raw_entry, user=user)
			except ValueError:
				invalid()
		return prepared


class RecordGraphemeLengthGuard:
	"""Evaluate Document._validate_length on perceived grapheme counts for varchar fields (CC-P257)."""

	def __init__(self, segmenter: GraphemeSegmenter | None = None) -> None:
		if segmenter is not None and not callable(getattr(segmenter, "length", None)):
			raise TypeError("RecordGraphemeLengthGuard requires a segmenter with length().")
		self._segmenter = GraphemeSegmenter() if segmenter is None else segmenter

	def needs_guard(
		self,
		submitted_values: Mapping[str, Any],
		table_rows: Mapping[str, Sequence[SubmittedChildRow]] | None = None,
	) -> bool:
		for candidate in submitted_values.values():
			if isinstance(candidate, str) and not candidate.isascii():
				if len(candidate) != self._segmenter.length(candidate):
					return True
		for rows in (table_rows or {}).values():
			for submitted_row in rows:
				for candidate in submitted_row.fields.values():
					if isinstance(candidate, str) and not candidate.isascii():
						if len(candidate) != self._segmenter.length(candidate):
							return True
		return False

	def install(self, doc) -> None:
		original_validate = getattr(doc, "_validate_length", None)
		get_valid_dict = getattr(doc, "get_valid_dict", None)
		throw_exceeded = getattr(doc, "throw_length_exceeded_error", None)
		doc_meta = getattr(doc, "meta", None)
		if not (callable(original_validate) and callable(get_valid_dict) and callable(throw_exceeded) and doc_meta):
			return

		segmenter = self._segmenter

		def _validate_grapheme_length() -> None:
			flags = getattr(frappe, "flags", None)
			if getattr(flags, "in_install", False) or getattr(doc_meta, "issingle", 0):
				return
			type_map = getattr(getattr(frappe, "db", None), "type_map", None)
			if not isinstance(type_map, Mapping):
				original_validate()
				return
			temporarily_cleared: dict[str, object] = {}
			for fieldname, raw_entry in get_valid_dict(ignore_virtual=True).items():
				field_def = doc_meta.get_field(fieldname)
				if not field_def or getattr(field_def, "fieldtype", None) == "Check":
					continue
				column_spec = type_map.get(field_def.fieldtype)
				column_kind = column_spec[0] if column_spec else None
				if column_kind != "varchar":
					continue
				default_limit = int(column_spec[1] or 0) if len(column_spec) > 1 else 0
				declared_raw = field_def.get("length")
				declared_limit = (
					int(declared_raw)
					if isinstance(declared_raw, int | str) and str(declared_raw).isdigit()
					else 0
				)
				max_graphemes = declared_limit or default_limit
				if max_graphemes <= 0:
					continue
				text_entry = "" if raw_entry is None else str(raw_entry)
				if segmenter.length(text_entry) > max_graphemes:
					throw_exceeded(field_def, max_graphemes, raw_entry)
				elif len(text_entry) > max_graphemes:
					temporarily_cleared[fieldname] = getattr(doc, fieldname, raw_entry)
			if not temporarily_cleared:
				original_validate()
				return
			try:
				for fieldname in temporarily_cleared:
					setattr(doc, fieldname, "")
				original_validate()
			finally:
				for fieldname, preserved in temporarily_cleared.items():
					setattr(doc, fieldname, preserved)

		doc._validate_length = _validate_grapheme_length


class RecordSaveService:
	"""Constructor-injected coordinator for new record creation and versioned record updates."""

	def __init__(
		self,
		*,
		request_reader: RecordSaveRequestReader | None = None,
		authorizer: RecordWriteAuthorizer | None = None,
		planner: ChildTablePlanner | None = None,
		applier: ChildTableApplier | None = None,
		text_normalizer: RecordTextNormalizer | None = None,
		phone_standardizer: RecordPhoneStandardizer | None = None,
		district_linker: RecordProvinceDistrictLinker | None = None,
		length_guard: RecordGraphemeLengthGuard | None = None,
		error_service: ErrorResponseService | None = None,
		segmenter: GraphemeSegmenter | None = None,
	) -> None:
		resolved_guard = RecordGraphemeLengthGuard(segmenter) if length_guard is None else length_guard
		self._request_reader = RecordSaveRequestReader() if request_reader is None else request_reader
		self._authorizer = RecordWriteAuthorizer() if authorizer is None else authorizer
		self._planner = ChildTablePlanner() if planner is None else planner
		self._applier = ChildTableApplier(length_guard=resolved_guard) if applier is None else applier
		self._text_normalizer = RecordTextNormalizer() if text_normalizer is None else text_normalizer
		self._phone_standardizer = (
			RecordPhoneStandardizer() if phone_standardizer is None else phone_standardizer
		)
		self._district_linker = (
			RecordProvinceDistrictLinker() if district_linker is None else district_linker
		)
		self._length_guard = resolved_guard
		self._error_service = error_response_service(segmenter) if error_service is None else error_service

	def _prepare_table_rows(
		self,
		meta: Any,
		user: str,
		table_rows: Mapping[str, Sequence[SubmittedChildRow]],
	) -> dict[str, tuple[SubmittedChildRow, ...]]:
		prepared_tables: dict[str, tuple[SubmittedChildRow, ...]] = {}
		for fieldname, submitted_rows in table_rows.items():
			table_field = meta.get_field(fieldname)
			child_doctype = getattr(table_field, "options", None) or table_field.get("options")
			child_meta = frappe.get_meta(child_doctype)
			prepared_rows: list[SubmittedChildRow] = []
			for submitted_row in submitted_rows:
				self._error_service.validate_field_values(child_meta, submitted_row.fields)
				normalized_fields = self._text_normalizer.prepare(child_meta, submitted_row.fields)
				standardized_fields = self._phone_standardizer.prepare(child_meta, user, normalized_fields)
				prepared_rows.append(
					SubmittedChildRow(
						row_name=submitted_row.row_name,
						row_version=submitted_row.row_version,
						fields=standardized_fields,
					)
				)
			prepared_tables[fieldname] = tuple(prepared_rows)
		return prepared_tables

	def _create_document(
		self,
		meta: Any,
		doctype: str,
		user: str,
		plain_values: dict[str, Any],
		table_rows: Mapping[str, Sequence[SubmittedChildRow]],
		*,
		needs_linker: bool,
	) -> dict[str, str]:
		plans = self._planner.plan_for_create(meta, table_rows)
		new_doc_builder = getattr(frappe, "new_doc", None)
		doc = (
			new_doc_builder(doctype)
			if callable(new_doc_builder)
			else frappe.get_doc({"doctype": doctype})
		)
		self._length_guard.install(doc)
		prepared_plain = (
			self._district_linker.prepare(meta, doc, user, plain_values) if needs_linker else plain_values
		)
		if prepared_plain:
			doc.update(prepared_plain)
		if plans:
			self._applier.apply(doc, plans)
		permission_checker = getattr(doc, "check_permission", None)
		if callable(permission_checker):
			permission_checker("create")
		doc.insert()
		return {"name": doc.name, "version": str(doc.modified)}

	def save(self, user: str) -> dict[str, str]:
		parsed = self._request_reader.read()
		doctype = parsed.doctype
		refuse_audit_history_update(doctype, runtime=frappe)
		if parsed.schema_token is not None:
			check_schema_version(
				doctype,
				parsed.record_name,
				user,
				parsed.schema_token,
				parsed.raw_values,
			)
		authorized = self._authorizer.authorize(
			doctype,
			user,
			parsed.raw_values,
			creating=parsed.creating,
		)
		meta = frappe.get_meta(doctype)
		self._error_service.validate_field_values(meta, authorized.plain_values)
		# CC-P254: plain-text fields are normalized to NFC before unique checks and storage.
		plain_values = self._text_normalizer.prepare(meta, authorized.plain_values)
		# CC-162: phone fields are stored in canonical E.164 form. An incomplete number answers 400.
		plain_values = self._phone_standardizer.prepare(meta, user, plain_values)
		table_rows = self._prepare_table_rows(meta, user, authorized.table_rows)

		needs_linker = self._district_linker.linked_pair(meta, plain_values) is not None
		needs_guard = self._length_guard.needs_guard(plain_values, table_rows)
		has_tables = bool(table_rows)
		conflict_message = frappe._(
			"Another member changed this record after you opened it. Open the latest version and save again.",
			context="shell.record_edit",
		)

		accepts_prepare = any(
			param_name == "prepare" or param.kind == inspect.Parameter.VAR_KEYWORD
			for param_name, param in inspect.signature(update_with_version).parameters.items()
		)
		prepare_callback = None
		if not parsed.creating and (needs_linker or needs_guard or has_tables or accepts_prepare):

			def prepare_callback(doc, incoming_plain):
				plans = self._planner.plan_for_update(
					meta,
					doc,
					parsed.record_version or "",
					table_rows,
					conflict_message,
				)
				self._length_guard.install(doc)
				prepared_plain = (
					self._district_linker.prepare(meta, doc, user, incoming_plain)
					if needs_linker
					else incoming_plain
				)
				if plans:
					self._applier.apply(doc, plans)
				return prepared_plain

		def _persist() -> dict[str, str]:
			try:
				if parsed.creating:
					return self._create_document(
						meta,
						doctype,
						user,
						plain_values,
						table_rows,
						needs_linker=needs_linker,
					)
				update_kwargs: dict[str, Any] = {"message": conflict_message}
				if prepare_callback is not None:
					update_kwargs["prepare"] = prepare_callback
				return update_with_version(
					doctype,
					parsed.record_name or "",
					parsed.record_version or "",
					plain_values,
					**update_kwargs,
				)
			except frappe.PermissionError:
				# The detailed permission message may identify another organization.
				clear = getattr(frappe, "clear_messages", None)
				if callable(clear):
					clear()
				frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
			except frappe.UniqueValidationError as error:
				frappe.clear_messages()
				fieldname = unique_field(error, doctype, parsed.record_name, plain_values)
				if fieldname:
					frappe.local.response["field_error"] = {"fieldname": fieldname, "code": "unique"}

			# Raise outside the handler so the database error cannot enter the response traceback.
			frappe.throw(
				frappe._(
					"This value is already in use. Enter a different value.",
					context="shell.record_edit",
				),
				frappe.ValidationError,
			)

		return self._error_service.run("collection.save_record", _persist)


def save_record(
	user: str,
	district_selector=None,
	phone_standardizer=None,
	segmenter: GraphemeSegmenter | None = None,
) -> dict[str, str]:
	"""Save a new record or the changed fields and child rows of one existing record."""
	coordinator = RecordSaveService(
		phone_standardizer=RecordPhoneStandardizer(phone_standardizer),
		district_linker=RecordProvinceDistrictLinker(district_selector),
		segmenter=segmenter,
	)
	return coordinator.save(user)
