# SPDX-License-Identifier: MIT
"""Normalize plain-text fields to Unicode NFC before save and count legacy non-NFC rows (CC-P254).

MariaDB stores text in `utf8mb4` with `utf8mb4_unicode_ci`, which does not fold canonically
equivalent composed (NFC) and decomposed (NFD) code-point sequences into one form before storing
or indexing them. Search folding already normalizes query text to NFC (`fold_search_text`), whereas
saved `Data` and `Text` columns previously kept their incoming form.

This module provides two constructor-injected services:

- `DocumentTextNormalizer` runs from `doc_events["*"]["validate"]` and normalizes `Data`,
  `Small Text`, `Text` and `Long Text` fields on parent and child rows to Unicode NFC while leaving
  `Code`, `Password` and `JSON` fields untouched, then checks unique plain-text fields with the NFC
  form.
- `UnnormalizedTextCounter` powers the hand-started `count-unnormalized-text` bench command and the
  `platform_core.api.meta.count_unnormalized_text` HTTP endpoint. It reads in bounded pages, writes
  no record and emits only field and record counts without exposing stored text or record names.
"""

import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import frappe

NFC_TEXT_FIELDTYPES = frozenset({"Data", "Small Text", "Text", "Long Text"})
UNTOUCHED_TEXT_FIELDTYPES = frozenset({"Code", "Password", "JSON"})
SCAN_BATCH_SIZE = 500
MAX_DOCTYPE_NAME_LENGTH = 140
ALLOWED_QUERY_KEYS = frozenset({"cmd", "_lang", "doctype"})
TRANSLATION_CONTEXT = "shell.text_normalization"


def validate_unnormalized_text_query() -> str | None:
	"""Validate HTTP query parameters for `count_unnormalized_text` and return any `doctype` filter."""
	local_ctx = getattr(frappe, "local", None)
	raw_form = getattr(local_ctx, "form_dict", None)
	if raw_form is None:
		raw_form = getattr(frappe, "form_dict", None)
	query_map = raw_form if isinstance(raw_form, Mapping) else {}
	if set(query_map) - ALLOWED_QUERY_KEYS:
		frappe.throw(
			frappe._("The request has invalid parameters.", context="shell.request"),
			frappe.ValidationError,
		)
	requested_doctype = query_map.get("doctype")
	if requested_doctype is None:
		return None
	if (
		not isinstance(requested_doctype, str)
		or not requested_doctype.strip()
		or len(requested_doctype.strip()) > MAX_DOCTYPE_NAME_LENGTH
	):
		frappe.throw(
			frappe._("The request has invalid parameters.", context="shell.request"),
			frappe.ValidationError,
		)
	return requested_doctype.strip()


def normalize_nfc_text(raw_text: str) -> str:
	"""Return `raw_text` normalized to Unicode Normalization Form C (NFC)."""
	if not isinstance(raw_text, str):
		raise TypeError("normalize_nfc_text expects a string.")
	return unicodedata.normalize("NFC", raw_text)


def _field_property(field: Any, property_name: str) -> Any:
	getter = getattr(field, "get", None)
	if callable(getter):
		found = getter(property_name)
		if found is not None:
			return found
	return getattr(field, property_name, None)


def is_nfc_text_field(field: Any) -> bool:
	"""True for stored `Data`, `Small Text`, `Text` and `Long Text` columns; False for virtual or code/JSON/password."""
	if field is None or bool(_field_property(field, "is_virtual")):
		return False
	return _field_property(field, "fieldtype") in NFC_TEXT_FIELDTYPES


def _row_cell(row: Any, fieldname: str) -> Any:
	if isinstance(row, Mapping):
		return row.get(fieldname)
	getter = getattr(row, "get", None)
	if callable(getter):
		return getter(fieldname)
	return getattr(row, fieldname, None)


def _set_row_cell(row: Any, fieldname: str, normalized_entry: str) -> None:
	setter = getattr(row, "set", None)
	if callable(setter):
		setter(fieldname, normalized_entry)
		return
	setattr(row, fieldname, normalized_entry)


def _is_new_row(row: Any) -> bool:
	is_new_method = getattr(row, "is_new", None)
	if callable(is_new_method):
		return bool(is_new_method())
	return bool(_row_cell(row, "__islocal")) or not bool(getattr(row, "name", None))


class DuplicateFieldError(Exception):
	"""Sanitized duplicate-key cause compatible with `UniqueValidationError` and `record_edit.unique_field`."""


class UniqueFieldStore(Protocol):
	"""Collaborator that checks whether another record already holds the NFC text in a unique field."""

	def has_duplicate(
		self,
		doctype: str,
		fieldname: str,
		normalized_text: str,
		*,
		exclude_name: str | None = None,
	) -> bool: ...


class SiteUniqueFieldStore:
	"""Read-only site database lookup for NFC uniqueness checks on plain-text unique fields."""

	def __init__(self, runtime: Any | None = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def has_duplicate(
		self,
		doctype: str,
		fieldname: str,
		normalized_text: str,
		*,
		exclude_name: str | None = None,
	) -> bool:
		active_runtime = self._active_runtime()
		flags = getattr(active_runtime, "flags", None)
		if any(getattr(flags, flag_name, False) for flag_name in ("in_install", "in_migrate")):
			return False
		get_meta = getattr(active_runtime, "get_meta", None)
		if not callable(get_meta):
			return False
		meta = get_meta(doctype)
		if getattr(meta, "issingle", False) or getattr(meta, "is_virtual", False):
			return False
		get_all = getattr(active_runtime, "get_all", None)
		if not callable(get_all):
			return False
		decomposed_text = unicodedata.normalize("NFD", normalized_text)
		lookup_forms = (
			[normalized_text]
			if decomposed_text == normalized_text
			else [normalized_text, decomposed_text]
		)
		query_filters: dict[str, Any] = {
			fieldname: lookup_forms[0] if len(lookup_forms) == 1 else ("in", lookup_forms)
		}
		if exclude_name:
			query_filters["name"] = ("!=", exclude_name)
		matched_rows = get_all(
			doctype,
			filters=query_filters,
			fields=["name", fieldname],
			limit=20,
		)
		for stored_row in matched_rows or ():
			stored_cell = _row_cell(stored_row, fieldname)
			if isinstance(stored_cell, str) and unicodedata.normalize("NFC", stored_cell) == normalized_text:
				return True
		return False


class DocumentTextNormalizer:
	"""Normalize plain-text fields on a document and enforce NFC uniqueness via an injected store."""

	def __init__(
		self,
		unique_store: UniqueFieldStore | None = None,
		*,
		runtime: Any | None = None,
	) -> None:
		if unique_store is not None and not callable(getattr(unique_store, "has_duplicate", None)):
			raise TypeError("DocumentTextNormalizer requires a unique_store with has_duplicate().")
		self._runtime = runtime
		self._unique_store = (
			SiteUniqueFieldStore(runtime=runtime) if unique_store is None else unique_store
		)

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def _meta_for(self, row: Any) -> Any:
		attached_meta = getattr(row, "meta", None)
		if attached_meta is not None and hasattr(attached_meta, "fields"):
			return attached_meta
		get_meta = getattr(self._active_runtime(), "get_meta", None)
		return get_meta(row.doctype) if callable(get_meta) else None

	@staticmethod
	def _sync_new_record_name(row: Any, meta: Any) -> None:
		"""Keep `row.name` in NFC on insert so `Document._sync_autoname_field` preserves NFC."""
		if not _is_new_row(row):
			return
		autoname = (getattr(meta, "autoname", None) or "").strip()
		if autoname.startswith("field:"):
			autoname_fieldname = autoname.removeprefix("field:").strip()
			get_field = getattr(meta, "get_field", None)
			autoname_field = (
				get_field(autoname_fieldname)
				if callable(get_field)
				else next(
					(
						candidate
						for candidate in getattr(meta, "fields", ())
						if _field_property(candidate, "fieldname") == autoname_fieldname
					),
					None,
				)
			)
			if autoname_field is not None and is_nfc_text_field(autoname_field):
				normalized_autoname = _row_cell(row, autoname_fieldname)
				if isinstance(normalized_autoname, str) and normalized_autoname.strip():
					row.name = normalized_autoname.strip()
			return
		if (autoname.startswith("format:") or autoname.lower() == "prompt") and isinstance(
			getattr(row, "name", None), str
		):
			row.name = unicodedata.normalize("NFC", row.name)

	def _raise_unique_violation(self, row: Any, fieldname: str) -> None:
		active_runtime = self._active_runtime()
		unique_error_cls = getattr(active_runtime, "UniqueValidationError", None) or getattr(
			active_runtime, "ValidationError", ValueError
		)
		cause = DuplicateFieldError(1062, f"Duplicate entry for key '{fieldname}'")
		raise unique_error_cls(row.doctype, getattr(row, "name", None) or "", cause)

	def normalize_document(self, doc: Any) -> None:
		get_children = getattr(doc, "get_all_children", None)
		children = get_children() if callable(get_children) else ()
		for row in (doc, *children):
			meta = self._meta_for(row)
			if meta is None:
				continue
			for field in getattr(meta, "fields", ()):
				if not is_nfc_text_field(field):
					continue
				fieldname = _field_property(field, "fieldname")
				if not isinstance(fieldname, str) or not fieldname:
					continue
				raw_entry = _row_cell(row, fieldname)
				if not isinstance(raw_entry, str):
					continue
				normalized_entry = unicodedata.normalize("NFC", raw_entry)
				if normalized_entry != raw_entry:
					_set_row_cell(row, fieldname, normalized_entry)

			self._sync_new_record_name(row, meta)

			exclude_name = None if _is_new_row(row) else (getattr(row, "name", None) or None)
			for field in getattr(meta, "fields", ()):
				if not is_nfc_text_field(field) or not bool(_field_property(field, "unique")):
					continue
				fieldname = _field_property(field, "fieldname")
				if not isinstance(fieldname, str) or not fieldname:
					continue
				current_entry = _row_cell(row, fieldname)
				if not isinstance(current_entry, str) or not current_entry.strip():
					continue
				normalized_entry = unicodedata.normalize("NFC", current_entry)
				if self._unique_store.has_duplicate(
					row.doctype,
					fieldname,
					normalized_entry,
					exclude_name=exclude_name,
				):
					self._raise_unique_violation(row, fieldname)


class RecordTextNormalizer:
	"""Normalize plain-text fields in versioned form-save payloads without touching code/JSON/password."""

	def prepare(self, meta: Any, field_entries: Mapping[str, Any]) -> dict[str, Any]:
		prepared = dict(field_entries)
		get_field = getattr(meta, "get_field", None)
		if not callable(get_field):
			return prepared
		for fieldname, raw_entry in field_entries.items():
			if not isinstance(raw_entry, str):
				continue
			field = get_field(fieldname)
			if field is not None and is_nfc_text_field(field):
				prepared[fieldname] = unicodedata.normalize("NFC", raw_entry)
		return prepared


@dataclass(frozen=True, slots=True)
class UnnormalizedFieldCount:
	"""Count of legacy non-NFC rows for one plain-text DocType column."""

	doctype: str
	fieldname: str
	fieldtype: str
	record_count: int

	def to_dict(self) -> dict[str, str | int]:
		return {
			"doctype": self.doctype,
			"fieldname": self.fieldname,
			"fieldtype": self.fieldtype,
			"record_count": self.record_count,
		}


@dataclass(frozen=True, slots=True)
class UnnormalizedTextReport:
	"""Read-only summary of plain-text fields and records outside Unicode NFC."""

	field_count: int
	record_count: int
	fields: tuple[UnnormalizedFieldCount, ...]

	def to_dict(self) -> dict[str, Any]:
		return {
			"field_count": self.field_count,
			"record_count": self.record_count,
			"fields": [entry.to_dict() for entry in self.fields],
		}


class TextScanSource(Protocol):
	"""Read-only collaborator supplying DocType schemas and paged rows to `UnnormalizedTextCounter`."""

	def list_doctypes(self, doctype: str | None = None) -> Sequence[str]: ...

	def text_fields_of(self, doctype: str) -> tuple[bool, Sequence[tuple[str, str]]]: ...

	def iter_records(
		self,
		doctype: str,
		fieldnames: Sequence[str],
		*,
		is_single: bool = False,
	) -> Iterable[tuple[str, Mapping[str, Any]]]: ...


class SiteTextScanSource:
	"""Paged, read-only Frappe data source for `UnnormalizedTextCounter`."""

	def __init__(self, runtime: Any | None = None, *, batch_size: int = SCAN_BATCH_SIZE) -> None:
		if type(batch_size) is not int or batch_size < 1:
			raise ValueError("batch_size must be a positive integer.")
		self._runtime = runtime
		self._batch_size = batch_size

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def list_doctypes(self, doctype: str | None = None) -> list[str]:
		active_runtime = self._active_runtime()
		if doctype is not None:
			if (
				not isinstance(doctype, str)
				or not doctype.strip()
				or len(doctype.strip()) > MAX_DOCTYPE_NAME_LENGTH
			):
				active_runtime.throw(
					active_runtime._("The request has invalid parameters.", context="shell.request"),
					active_runtime.ValidationError,
				)
			cleaned_doctype = doctype.strip()
			if not active_runtime.db.exists("DocType", cleaned_doctype):
				active_runtime.throw(
					active_runtime._(
						"The requested DocType does not exist.",
						context=TRANSLATION_CONTEXT,
					),
					active_runtime.ValidationError,
				)
			if not active_runtime.has_permission(cleaned_doctype, "read"):
				active_runtime.throw(
					active_runtime._("Permission denied"),
					active_runtime.PermissionError,
				)
			return [cleaned_doctype]

		doctypes: list[str] = []
		cursor_name: str | None = None
		while True:
			page_filters: dict[str, Any] = {"is_virtual": 0}
			if cursor_name is not None:
				page_filters["name"] = (">", cursor_name)
			batch = active_runtime.get_all(
				"DocType",
				filters=page_filters,
				fields=["name"],
				order_by="name asc",
				limit=self._batch_size,
			)
			if not batch:
				break
			last_seen = cursor_name
			for row in batch:
				doctype_name = _row_cell(row, "name")
				if not isinstance(doctype_name, str) or not doctype_name:
					continue
				last_seen = doctype_name
				if active_runtime.has_permission(doctype_name, "read"):
					doctypes.append(doctype_name)
			if len(batch) < self._batch_size or last_seen == cursor_name:
				break
			cursor_name = last_seen
		return doctypes

	def text_fields_of(self, doctype: str) -> tuple[bool, list[tuple[str, str]]]:
		active_runtime = self._active_runtime()
		meta = active_runtime.get_meta(doctype)
		if getattr(meta, "is_virtual", False):
			return False, []
		text_fields: list[tuple[str, str]] = []
		for field in getattr(meta, "fields", ()):
			if not is_nfc_text_field(field):
				continue
			fieldname = _field_property(field, "fieldname")
			fieldtype = _field_property(field, "fieldtype")
			if isinstance(fieldname, str) and fieldname and isinstance(fieldtype, str):
				text_fields.append((fieldname, fieldtype))
		return bool(getattr(meta, "issingle", False)), text_fields

	def iter_records(
		self,
		doctype: str,
		fieldnames: Sequence[str],
		*,
		is_single: bool = False,
	) -> Iterable[tuple[str, Mapping[str, Any]]]:
		if not fieldnames:
			return
		active_runtime = self._active_runtime()
		if is_single:
			single_row = {
				fieldname: active_runtime.db.get_single_value(doctype, fieldname)
				for fieldname in fieldnames
			}
			yield doctype, single_row
			return

		table_exists = getattr(getattr(active_runtime, "db", None), "table_exists", None)
		if callable(table_exists) and not table_exists(doctype):
			return

		cursor_name: str | None = None
		while True:
			page_filters: dict[str, Any] = {} if cursor_name is None else {"name": (">", cursor_name)}
			batch = active_runtime.get_all(
				doctype,
				filters=page_filters,
				fields=["name", *fieldnames],
				order_by="name asc",
				limit=self._batch_size,
			)
			if not batch:
				break
			last_seen = cursor_name
			for stored_row in batch:
				row_name = _row_cell(stored_row, "name")
				row_key = str(row_name) if row_name is not None else ""
				last_seen = row_key
				if isinstance(stored_row, Mapping):
					yield row_key, stored_row
				else:
					yield row_key, {fieldname: _row_cell(stored_row, fieldname) for fieldname in fieldnames}
			if len(batch) < self._batch_size or last_seen == cursor_name:
				break
			cursor_name = last_seen


class UnnormalizedTextCounter:
	"""Count plain-text fields and legacy records outside Unicode NFC without writing anything."""

	def __init__(
		self,
		scan_source: TextScanSource | None = None,
		*,
		runtime: Any | None = None,
	) -> None:
		if scan_source is not None and (
			not callable(getattr(scan_source, "list_doctypes", None))
			or not callable(getattr(scan_source, "text_fields_of", None))
			or not callable(getattr(scan_source, "iter_records", None))
		):
			raise TypeError(
				"UnnormalizedTextCounter requires a scan_source with list_doctypes(), "
				"text_fields_of() and iter_records()."
			)
		self._scan_source = (
			SiteTextScanSource(runtime=runtime) if scan_source is None else scan_source
		)

	def count(self, doctype: str | None = None) -> UnnormalizedTextReport:
		reported_fields: list[UnnormalizedFieldCount] = []
		total_record_count = 0
		for current_doctype in self._scan_source.list_doctypes(doctype):
			is_single, text_fields = self._scan_source.text_fields_of(current_doctype)
			if not text_fields:
				continue
			counts_by_field: dict[str, int] = {
				fieldname: 0 for fieldname, _unused_fieldtype in text_fields
			}
			affected_records = 0
			fieldnames = [fieldname for fieldname, _unused_fieldtype in text_fields]
			for _record_name, stored_row in self._scan_source.iter_records(
				current_doctype,
				fieldnames,
				is_single=is_single,
			):
				row_has_unnormalized = False
				for fieldname, _fieldtype in text_fields:
					cell_text = _row_cell(stored_row, fieldname)
					if isinstance(cell_text, str) and unicodedata.normalize("NFC", cell_text) != cell_text:
						counts_by_field[fieldname] += 1
						row_has_unnormalized = True
				if row_has_unnormalized:
					affected_records += 1
			total_record_count += affected_records
			for fieldname, fieldtype in text_fields:
				if counts_by_field[fieldname] > 0:
					reported_fields.append(
						UnnormalizedFieldCount(
							doctype=current_doctype,
							fieldname=fieldname,
							fieldtype=fieldtype,
							record_count=counts_by_field[fieldname],
						)
					)
		return UnnormalizedTextReport(
			field_count=len(reported_fields),
			record_count=total_record_count,
			fields=tuple(reported_fields),
		)


def normalize_document_text(doc: Any, method: str | None = None) -> None:
	"""`doc_events["*"]["validate"]`: normalize plain-text fields to NFC and check NFC uniqueness."""
	DocumentTextNormalizer().normalize_document(doc)


def count_unnormalized_text_report(doctype: str | None = None) -> dict[str, Any]:
	"""Count plain-text fields and records outside Unicode NFC for a System Manager. Read only."""
	frappe.only_for("System Manager", message=True)
	if not frappe.has_permission("DocType", "read"):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	return UnnormalizedTextCounter().count(doctype=doctype).to_dict()
