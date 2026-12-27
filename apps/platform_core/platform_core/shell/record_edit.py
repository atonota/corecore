# SPDX-License-Identifier: MIT
"""Save a form only when the member read the latest version of the record (CC-34).

The form sends the record's `modified` value as `version` (contracts/idempotency.md, section 7).
`update_with_version` locks the record, checks the write right and compares the versions. An old
form changes nothing; the member is told to open the latest version. Changes are never merged.

The form also sends the `schema_version` of the shared schema it was built from (CC-85). The
server compares it with the current field definition before anything else. A form from an old
definition saves nothing. The reply asks the member to refresh the form and returns the typed
values, so the refreshed form loses no field.
"""

import inspect
import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

import frappe
from frappe.model import NO_VALUE_FIELDS, get_permitted_fields

from platform_core.audit_history import refuse_audit_history_update
from platform_core.sdk.grapheme import GraphemeSegmenter, grapheme_length
from platform_core.shell import number_bounds
from platform_core.shell.error_response import error_response_service
from platform_core.shell.schema_version import schema_version
from platform_core.shell.session_locale import IdentityViewMasker
from platform_core.shell.text_normalization import RecordTextNormalizer
from platform_core.version_check import update_with_version

FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_NAME_LENGTH = 140
MAX_VERSION_LENGTH = 32
MAX_SCHEMA_VERSION_LENGTH = 64
MAX_VALUES = 100
MAX_VALUES_BYTES = 65_536
TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}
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


def read_values(raw: object) -> dict[str, Any]:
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
	for fieldname, field_value in raw.items():
		if not isinstance(fieldname, str) or not FIELD_PATTERN.fullmatch(fieldname):
			invalid()
		if not isinstance(field_value, SCALAR_TYPES):
			invalid()
	# JSON requests arrive already decoded. Bound the UTF-8 object representation too.
	try:
		encoded = json.dumps(raw, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
	except ValueError:
		invalid()
	if len(encoded) > MAX_VALUES_BYTES:
		invalid()
	return raw


def check_schema_version(doctype: str, name: str, user: str, sent: str, values: dict[str, Any]) -> None:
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


def writable_fields(meta, doctype: str, user: str) -> set[str]:
	"""Resolve on the server the fields this member may write (CC-83).

	Frappe lists the fields by permission level. A masked field that the member cannot unmask is
	also protected: the member reads only its mask, so the form cannot change it. The metadata
	reply leaves the same fields out of `writable` (shell/metadata.visible_schema).
	"""
	permitted = set(get_permitted_fields(doctype, user=user, permission_type="write", ignore_virtual=True))
	return permitted - {field.fieldname for field in meta.get_masked_fields()}


def check_writable(
	doctype: str,
	user: str,
	values: dict[str, Any],
	view_masker: IdentityViewMasker | None = None,
) -> None:
	"""Allow only plain fields of this DocType that the member may write."""
	meta = frappe.get_meta(doctype)
	if meta.istable:
		invalid()
	masker = IdentityViewMasker() if view_masker is None else view_masker
	for fieldname in values:
		field = meta.get_field(fieldname)
		if (
			not field
			or field.read_only
			or field.fieldtype == "Read Only"
			or field.fieldtype in TABLE_FIELDTYPES
			or field.fieldtype in NO_VALUE_FIELDS
		):
			invalid()
		if masker.rule_for(doctype, fieldname) is not None and masker.is_masked_placeholder(
			values[fieldname]
		):
			invalid()
	writable = writable_fields(meta, doctype, user)
	writable -= masker.masked_fields_for_view(doctype, values.keys(), user)
	if not writable.issuperset(values):
		frappe.throw(
			frappe._("You cannot change one of these fields.", context="shell.record_edit"),
			frappe.PermissionError,
		)
	# CC-80: after the write check, so the limits of a field the member cannot change stay hidden.
	for fieldname, field_value in values.items():
		number_bounds.check_value(meta.get_field(fieldname), field_value)


def unique_field(error: Exception, doctype: str, name: str, values: dict[str, Any]) -> str | None:
	"""Map Frappe's database constraint only to a submitted, write-checked field."""
	if len(error.args) != 3 or error.args[:2] != (doctype, name):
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
	if fieldname in values and frappe.get_meta(doctype).get_field(fieldname).get("unique"):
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

	def needs_guard(self, submitted_values: Mapping[str, Any]) -> bool:
		for candidate in submitted_values.values():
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
				declared_limit = int(declared_raw) if isinstance(declared_raw, int | str) and str(declared_raw).isdigit() else 0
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


def save_record(
	user: str,
	district_selector=None,
	phone_standardizer=None,
	segmenter: GraphemeSegmenter | None = None,
) -> dict[str, str]:
	"""Save the changed fields of one record. Return its name and its new version."""
	form = frappe.form_dict
	doctype = short_text(form.get("doctype"), MAX_NAME_LENGTH)
	name = short_text(form.get("name"), MAX_NAME_LENGTH)
	version = short_text(form.get("version"), MAX_VERSION_LENGTH)
	values = read_values(form.get("values"))
	refuse_audit_history_update(doctype, runtime=frappe)
	sent_schema = form.get("schema_version")
	if sent_schema is not None:
		check_schema_version(doctype, name, user, short_text(sent_schema, MAX_SCHEMA_VERSION_LENGTH), values)
	check_writable(doctype, user, values)
	meta = frappe.get_meta(doctype)
	service = error_response_service(segmenter)
	service.validate_field_values(meta, values)
	# CC-P254: plain-text fields are normalized to NFC before unique checks and storage.
	values = RecordTextNormalizer().prepare(meta, values)
	# CC-162: phone fields are stored in canonical E.164 form. An incomplete number answers 400.
	values = RecordPhoneStandardizer(phone_standardizer).prepare(meta, user, values)
	linker = RecordProvinceDistrictLinker(district_selector)
	length_guard = RecordGraphemeLengthGuard(segmenter)
	needs_linker = linker.linked_pair(meta, values) is not None
	needs_guard = length_guard.needs_guard(values)
	accepts_prepare = any(
		param_name == "prepare" or param.kind == inspect.Parameter.VAR_KEYWORD
		for param_name, param in inspect.signature(update_with_version).parameters.items()
	)
	prepare_callback = None
	if needs_linker or needs_guard or accepts_prepare:

		def prepare_callback(doc, incoming_values):
			length_guard.install(doc)
			if needs_linker:
				return linker.prepare(meta, doc, user, incoming_values)
			return incoming_values

	def _persist() -> dict[str, str]:
		try:
			update_kwargs: dict[str, Any] = {
				"message": frappe._(
					"Another member changed this record after you opened it. Open the latest version and save again.",
					context="shell.record_edit",
				),
			}
			if prepare_callback is not None:
				update_kwargs["prepare"] = prepare_callback
			return update_with_version(
				doctype,
				name,
				version,
				values,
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
			fieldname = unique_field(error, doctype, name, values)
			if fieldname:
				frappe.local.response["field_error"] = {"fieldname": fieldname, "code": "unique"}

		# Raise outside the handler so the database error cannot enter the response traceback.
		frappe.throw(
			frappe._("This value is already in use. Enter a different value.", context="shell.record_edit"),
			frappe.ValidationError,
		)

	return service.run("collection.save_record", _persist)
