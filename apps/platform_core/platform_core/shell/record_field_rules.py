# SPDX-License-Identifier: MIT
"""Field rules applied to submitted values before a record save stores them (CC-P503).

The rules link the province and district fields (CC-161), store phone numbers in E.164 form
(CC-162) and count text length in perceived characters (CC-P257). `platform_core.shell.record_edit`
binds each rule to Frappe through `RecordEditPort`.
"""

import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from platform_core.sdk.grapheme import GraphemeSegmenter
from platform_core.shell.record_child_rows import RecordEditPort, SubmittedChildRow

PROVINCE_DISTRICT_PAIRS = (("province", "district"), ("state", "custom_trl_district"))
COUNTRY_FIELDS = ("country", "billing_country")
TURKISH_COUNTRY_VALUES = frozenset({"Türkiye", "Turkey", "TR"})
PLAIN_ADDRESS_FIELDTYPES = frozenset({"Data", "Select", "Autocomplete", "Link"})


class RecordProvinceDistrictLinker:
	"""Keep linked province and district fields consistent on versioned record saves (CC-161)."""

	_port: ClassVar[RecordEditPort]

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

	def _clean_optional_place(self, raw_place: object) -> str:
		if raw_place is None:
			return ""
		if not isinstance(raw_place, str):
			self._port.reject()
		return unicodedata.normalize("NFC", raw_place.strip())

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
		previous_province = self._clean_optional_place(getattr(doc, province_field, None))
		previous_district = self._clean_optional_place(getattr(doc, district_field, None))
		next_province = (
			self._clean_optional_place(field_values[province_field]) if province_in_request else previous_province
		)
		province_changed = province_in_request and (
			fold_search_text(previous_province, "tr-TR") != fold_search_text(next_province, "tr-TR")
		)
		prepared = dict(field_values)

		if not next_province:
			if district_in_request:
				if self._clean_optional_place(field_values[district_field]):
					self._port.reject()
				prepared[district_field] = "" if field_values[district_field] is not None else None
			elif province_changed and previous_district:
				self._port.check_writable(meta.name, user, {district_field: ""})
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
				self._port.reject()
			if province_in_request:
				prepared[province_field] = loaded_state.province
			if district_in_request:
				requested_district = self._clean_optional_place(field_values[district_field])
				if not requested_district:
					prepared[district_field] = "" if field_values[district_field] is not None else None
				else:
					try:
						selected_state = selector.select_district(
							loaded_state, requested_district, user=user
						)
					except ValueError:
						self._port.reject()
					prepared[district_field] = selected_state.district
			elif province_changed and previous_district:
				self._port.check_writable(meta.name, user, {district_field: ""})
				prepared[district_field] = ""
			return prepared

		if province_in_request:
			prepared[province_field] = next_province
		if province_changed and not district_in_request and previous_district:
			self._port.check_writable(meta.name, user, {district_field: ""})
			prepared[district_field] = ""
		return prepared


def is_phone_field(field) -> bool:
	"""True when the DocType field schema marks a phone number."""
	fieldtype = getattr(field, "fieldtype", None)
	options = getattr(field, "options", None)
	return fieldtype == "Phone" or (fieldtype == "Data" and options == "Phone")


class RecordPhoneStandardizer:
	"""Standardize phone fields of a record save into canonical E.164 values (CC-162)."""

	_port: ClassVar[RecordEditPort]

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
				self._port.reject()
		return prepared


class RecordGraphemeLengthGuard:
	"""Evaluate Document._validate_length on perceived grapheme counts for varchar fields (CC-P257)."""

	_port: ClassVar[RecordEditPort]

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
		port = self._port

		def _validate_grapheme_length() -> None:
			framework = port.runtime()
			flags = getattr(framework, "flags", None)
			if getattr(flags, "in_install", False) or getattr(doc_meta, "issingle", 0):
				return
			type_map = getattr(getattr(framework, "db", None), "type_map", None)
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

