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

Child row planning lives in `record_child_rows` and the field rules live in `record_field_rules`
(CC-P503). This module binds them to Frappe through `_FrappeRecordPort` and keeps every public
name importable from here.
"""

import inspect
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import frappe
from frappe.model import NO_VALUE_FIELDS, get_permitted_fields

from platform_core import version_check as _version_check
from platform_core.audit_history import refuse_audit_history_update
from platform_core.sdk.grapheme import GraphemeSegmenter, grapheme_length
from platform_core.shell import number_bounds, record_child_rows, record_field_rules
from platform_core.shell.error_response import ErrorResponseService, error_response_service
from platform_core.shell.record_child_rows import (
	TABLE_FIELDTYPES,
	ChildRowAddition,
	ChildRowDeletion,
	ChildRowUpdate,
	ChildTableApplier,
	ChildTablePlan,
	SubmittedChildRow,
)
from platform_core.shell.record_field_rules import (
	COUNTRY_FIELDS,
	PLAIN_ADDRESS_FIELDTYPES,
	PROVINCE_DISTRICT_PAIRS,
	TURKISH_COUNTRY_VALUES,
	is_phone_field,
)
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
CHILD_ROW_META_KEYS = frozenset({"name", "idx", "version"})
SCALAR_TYPES = (str, int, float, bool, type(None))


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


class _FrappeRecordPort:
	"""Resolve Frappe-bound helpers from this module at call time, so one patch point stays here."""

	@staticmethod
	def runtime() -> Any:
		return frappe

	@staticmethod
	def reject() -> None:
		invalid()

	@staticmethod
	def conflict_error() -> type[BaseException]:
		return VersionConflictError

	@staticmethod
	def check_writable(doctype: str, user: str, values: dict[str, Any]) -> None:
		check_writable(doctype, user, values)

	@staticmethod
	def version_guard() -> "ChildRowVersionGuard":
		return ChildRowVersionGuard()


class ChildRowVersionGuard(record_child_rows.ChildRowVersionGuard):
	"""Version guard bound to this module's Frappe runtime and conflict error."""

	_port = _FrappeRecordPort


class ChildTablePlanner(record_child_rows.ChildTablePlanner):
	"""Child table planner bound to this module's 400 refusal and version guard."""

	_port = _FrappeRecordPort


class RecordProvinceDistrictLinker(record_field_rules.RecordProvinceDistrictLinker):
	"""Province and district linker bound to this module's refusal and field write check."""

	_port = _FrappeRecordPort


class RecordPhoneStandardizer(record_field_rules.RecordPhoneStandardizer):
	"""Phone standardizer bound to this module's 400 refusal."""

	_port = _FrappeRecordPort


class RecordGraphemeLengthGuard(record_field_rules.RecordGraphemeLengthGuard):
	"""Grapheme length guard bound to this module's Frappe runtime."""

	_port = _FrappeRecordPort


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
