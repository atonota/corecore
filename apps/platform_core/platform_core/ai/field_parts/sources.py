# SPDX-License-Identifier: MIT
"""Attachment value suggestions, cited source verification and the field read guard."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.field_parts.access import (
	readable,
)
from platform_core.ai.field_parts.meta import (
	_masked,
	_permitted,
	get_meta,
	is_personal,
)
from platform_core.ai.field_parts.type_policy import (
	FieldAiPolicy,
	FieldPolicyService,
	field_policy_service,
)
from platform_core.ai.source_reason import cited_reason

if TYPE_CHECKING:
	from frappe.model.meta import Meta

# CC-116: suggest one field value from a file attached to the record.
FILE_SUGGESTION_TYPES = frozenset({"Data", "Small Text", "Int", "Float", "Currency", "Date", "Datetime"})
# Frappe stores a Data field in varchar(140) unless the field sets its own length.
_FILE_TEXT_LENGTHS = {"Data": 140, "Small Text": 4096}


@dataclass(frozen=True, slots=True)
class FileExtractionRequest:
	"""What a permitted extractor receives: the target field, file and optional reading hints."""

	fieldname: str
	fieldtype: str
	file_name: str
	content: bytes | str
	expected_language: str | None = None
	writing_direction: str | None = None


@dataclass(frozen=True, slots=True)
class FileValueSuggestion:
	"""One value for the target field and the page of the file it came from."""

	field: str
	suggested: Any
	page: int
	seal_detected: bool | None = None


def _file_denied(file_name: object) -> ToolDenied:
	return ToolDenied(
		"file_not_permitted",
		_("You may not read file {0}.", context=CONTEXT).format(
			file_name if isinstance(file_name, str) else ""
		),
	)


def attachment_readable(file_name: object) -> bool:
	"""Whether the user may read the file now."""
	try:
		readable_attachment(file_name)
	except ToolDenied:
		return False
	return True


def readable_attachment(file_name: object):
	"""Return the File document if the user may read it now.

	Frappe's File permission covers the owner, shares and the record the file is attached to.
	A file whose share was removed fails here, before its content is read.
	"""
	if not isinstance(file_name, str) or not file_name.strip():
		raise _file_denied(file_name)
	try:
		file_doc = frappe.get_doc("File", file_name)
	except frappe.DoesNotExistError:
		frappe.clear_messages()
		raise _file_denied(file_name) from None
	if (
		bool(getattr(file_doc, "is_folder", 0))
		or frappe.has_permission("File", ptype="read", doc=file_doc) is not True
	):
		raise _file_denied(file_name)
	return file_doc


def _file_value(field, candidate: Any) -> Any:
	"""The value in the field's own form, or None when it does not fit the field."""
	from datetime import date, datetime
	from math import isfinite

	fieldtype = getattr(field, "fieldtype", None)
	if fieldtype == "Date":
		if not isinstance(candidate, str):
			return None
		try:
			return date.fromisoformat(candidate.strip()).isoformat()
		except ValueError:
			return None
	if fieldtype == "Datetime":
		if not isinstance(candidate, str):
			return None
		try:
			return datetime.fromisoformat(candidate.strip()).strftime("%Y-%m-%d %H:%M:%S")
		except ValueError:
			return None
	if fieldtype == "Int":
		return candidate if type(candidate) is int else None
	if fieldtype in ("Float", "Currency"):
		return candidate if type(candidate) in (int, float) and isfinite(candidate) else None
	if fieldtype in _FILE_TEXT_LENGTHS:
		if not isinstance(candidate, str) or not candidate.strip():
			return None
		declared = getattr(field, "length", 0)
		limit = _FILE_TEXT_LENGTHS[fieldtype]
		if type(declared) is int and 0 < declared:
			limit = min(declared, limit)
		if len(candidate) > limit or (fieldtype == "Data" and any(ch in candidate for ch in "\r\n")):
			return None
		if any(ord(ch) < 32 and ch not in "\r\n\t" for ch in candidate):
			return None
		return candidate
	return None


class FileValueExtractionService:
	"""Ask a permitted extractor for one field value. The service never writes the record.

	Keep only the value, page and optional seal flag. File content and values are never logged.
	"""

	def __init__(self, extractor):
		if not callable(extractor):
			raise TypeError("FileValueExtractionService requires a callable extractor.")
		self._extractor = extractor

	def suggest(
		self,
		field,
		file_doc,
		*,
		expected_language: str | None = None,
		writing_direction: str | None = None,
	) -> FileValueSuggestion | None:
		fieldtype = getattr(field, "fieldtype", None)
		fieldname = getattr(field, "fieldname", None)
		if fieldtype not in FILE_SUGGESTION_TYPES or not isinstance(fieldname, str):
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} does not take file suggestions.", context=CONTEXT).format(fieldname or ""),
			)
		if writing_direction not in (None, "ltr", "rtl", "vertical"):
			raise ValueError("Invalid document writing direction.")
		if expected_language is not None and (
			not isinstance(expected_language, str)
			or not re.fullmatch(r"[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8}){0,8}", expected_language)
		):
			raise ValueError("Invalid document language tag.")
		request = FileExtractionRequest(
			fieldname,
			fieldtype,
			getattr(file_doc, "file_name", "") or "",
			file_doc.get_content(),
			expected_language,
			writing_direction,
		)
		try:
			answer = self._extractor(request)
		except TimeoutError:
			return None
		if not isinstance(answer, dict):
			return None
		page = answer.get("page")
		if type(page) is not int or page < 1:
			return None
		field_value = _file_value(field, answer.get("value"))
		if field_value is None:
			return None
		seal = answer.get("seal_detected")
		return FileValueSuggestion(fieldname, field_value, page, seal if isinstance(seal, bool) else None)


MAX_SUGGESTION_SOURCES = 10
MAX_SOURCE_LABEL = 140
_SOURCE_KEYS = frozenset({"field", "doctype", "name", "label", "reason"})
_REQUIRED_SOURCE_KEYS = ("field", "doctype", "name")


def _source_denied() -> ToolDenied:
	# One fixed answer for every failed source. It never repeats the cited name, label or link,
	# and a record the user may not read reads the same as a record that does not exist.
	return ToolDenied(
		"source_not_verified",
		_(
			"A cited source could not be verified. Cite only records you read with the read tools.",
			context=CONTEXT,
		),
	)


def _readable_source_meta(doctype: str) -> "Meta":
	"""The same DocType gates as the read tools. A source is a record the model may read."""
	from platform_core.ai.tools.read import readable_meta

	return readable_meta(doctype)


def _stored_record(doctype: str, name: str):
	try:
		return frappe.get_doc(doctype, name)
	except frappe.DoesNotExistError:
		frappe.clear_messages()
		return None


def _may_read_record(doctype: str, record) -> bool:
	# Frappe may add a denial message to the response. The message would show that the record exists.
	previous = frappe.flags.mute_messages
	frappe.flags.mute_messages = True
	try:
		return bool(frappe.has_permission(doctype, "read", doc=record, user=frappe.session.user))
	finally:
		frappe.flags.mute_messages = previous


def source_link(doctype: str, name: str) -> str:
	"""The desk address of a record on the current site. The server builds it, never the model."""
	from urllib.parse import quote

	return f"/app/{quote(doctype.strip().lower().replace(' ', '-'), safe='')}/{quote(name, safe='')}"


class SuggestionSourceVerifier:
	"""Match the sources a model cites for a field proposal against the allowed records (CC-118).

	An allowed source is a record the user may read through the AI read tools. Each citation
	names the proposed field and the record by DocType and name. The model may add the label it
	saw. The server checks that label and builds the label and link it shows itself. A citation
	that fails any check refuses the whole proposal, so no made-up source is ever shown.
	"""

	def __init__(
		self,
		meta_reader: Callable[[str], "Meta"] | None = None,
		record_reader: Callable[[str, str], Any] | None = None,
		read_permission: Callable[[str, Any], bool] | None = None,
		readable_fields: Callable[["Meta"], set[str]] | None = None,
	):
		for collaborator in (meta_reader, record_reader, read_permission, readable_fields):
			if collaborator is not None and not callable(collaborator):
				raise TypeError("SuggestionSourceVerifier collaborators must be callable.")
		self._meta_reader = meta_reader or _readable_source_meta
		self._record_reader = record_reader or _stored_record
		self._read_permission = read_permission or _may_read_record
		self._readable_fields = readable_fields or readable

	def verify(self, proposed_fields: set[str], cited: Any) -> dict[str, list[dict[str, str]]]:
		"""The verified sources by proposed field name. No citation gives an empty dict."""
		if cited is None:
			return {}
		if not isinstance(cited, list) or len(cited) > MAX_SUGGESTION_SOURCES:
			raise _source_denied()
		verified: dict[str, list[dict[str, str]]] = {}
		for citation in cited:
			fieldname, source = self._verify_one(proposed_fields, citation)
			shown = verified.setdefault(fieldname, [])
			if source not in shown:
				shown.append(source)
		return verified

	def _verify_one(self, proposed_fields: set[str], citation: Any) -> tuple[str, dict[str, str]]:
		if not isinstance(citation, dict) or not set(citation) <= _SOURCE_KEYS:
			raise _source_denied()
		values = [citation.get(key) for key in _REQUIRED_SOURCE_KEYS]
		if not all(isinstance(part, str) and part.strip() for part in values):
			raise _source_denied()
		fieldname, doctype, name = values
		cited_label = citation.get("label")
		if fieldname not in proposed_fields or (cited_label is not None and not isinstance(cited_label, str)):
			raise _source_denied()
		try:
			meta = self._meta_reader(doctype)
		except ToolDenied:
			raise _source_denied() from None
		record = self._record_reader(doctype, name)
		if record is None or self._read_permission(doctype, record) is not True:
			raise _source_denied()
		label = self._label(meta, record, name)
		if cited_label is not None and cited_label.strip() != label:
			raise _source_denied()
		shown = {"doctype": doctype, "name": name, "label": label, "link": source_link(doctype, name)}
		return fieldname, shown | cited_reason(citation, _source_denied)

	def _label(self, meta: "Meta", record, name: str) -> str:
		"""The record title when the user may read it and it is not personal. Else the name."""
		title_field = getattr(meta, "title_field", None)
		field = meta.get_field(title_field) if title_field else None
		if (
			field is None
			or title_field not in self._readable_fields(meta)
			or policy.is_secret_field(field)
			or is_personal(field)
		):
			return name
		title = record.get(title_field)
		if not isinstance(title, str) or not title.strip():
			return name
		return title.strip()[:MAX_SOURCE_LABEL]


def suggestion_source_verifier() -> SuggestionSourceVerifier:
	"""Build the production source verifier with its injected collaborators."""
	return SuggestionSourceVerifier()


@dataclass(frozen=True, slots=True)
class PermittedFieldSchema:
	"""Server-verified field permission descriptor carrying no record values."""

	fieldname: str
	fieldtype: str
	editable: bool
	ai_policy: FieldAiPolicy


class FieldReadPermissionGuard:
	"""Compare requested schema field names against server read permissions on a document."""

	def __init__(self, field_policies: FieldPolicyService):
		if field_policies is None or not callable(getattr(field_policies, "assign", None)):
			raise TypeError("FieldReadPermissionGuard requires a FieldPolicyService.")
		self.field_policies = field_policies

	def permitted_fields(self, doc) -> tuple[PermittedFieldSchema, ...]:
		session_user = getattr(getattr(frappe, "session", None), "user", None)
		doctype = getattr(doc, "doctype", None)
		blocked = policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES
		if (
			not session_user
			or session_user == "Guest"
			or not isinstance(doctype, str)
			or not doctype
			or doctype in blocked
		):
			return ()
		if not frappe.has_permission(doctype, ptype="read", doc=doc):
			return ()
		try:
			source_meta = get_meta(doctype)
		except ToolDenied:
			return ()
		if (
			policy.is_closed_by_app(doctype)
			or policy.is_framework_doctype(source_meta)
			or bool(getattr(source_meta, "istable", False))
		):
			return ()
		read_names = _permitted(source_meta, "read", None) - _masked(source_meta, None)
		can_write_doc = bool(frappe.has_permission(doctype, ptype="write", doc=doc))
		write_names = _permitted(source_meta, "write", None) if can_write_doc else set()
		descriptors: list[PermittedFieldSchema] = []
		for field in getattr(source_meta, "fields", ()):
			fieldname = getattr(field, "fieldname", None)
			if (
				not isinstance(fieldname, str)
				or not fieldname
				or fieldname not in read_names
				or bool(getattr(field, "hidden", False))
				or bool(getattr(field, "mask", False))
				or policy.is_secret_field(field)
				or is_personal(field)
			):
				continue
			can_write_field = fieldname in write_names
			assigned = self.field_policies.assign(
				doctype,
				field,
				can_read_field=True,
				can_write_field=can_write_field,
				write_open=can_write_doc,
			)
			if not assigned.outbound_allowed or "read" not in assigned.capabilities:
				continue
			can_edit = (
				can_write_field
				and not bool(getattr(field, "read_only", False))
				and self.field_policies.allows_write(doctype, field)
			)
			descriptors.append(
				PermittedFieldSchema(
					fieldname=fieldname,
					fieldtype=str(getattr(field, "fieldtype", "") or ""),
					editable=can_edit,
					ai_policy=assigned,
				)
			)
		return tuple(descriptors)

	def verify_requested_fields(
		self, doc, requested_fields: Sequence[str]
	) -> tuple[PermittedFieldSchema, ...]:
		if not isinstance(requested_fields, (list, tuple)):
			raise ValueError("Expected a sequence of field names")
		seen_names: set[str] = set()
		cleaned_names: list[str] = []
		for fieldname in requested_fields:
			if not isinstance(fieldname, str) or not fieldname.strip() or fieldname in seen_names:
				raise ValueError("Invalid field")
			seen_names.add(fieldname)
			cleaned_names.append(fieldname)
		permitted_by_name = {entry.fieldname: entry for entry in self.permitted_fields(doc)}
		verified: list[PermittedFieldSchema] = []
		for fieldname in cleaned_names:
			if fieldname not in permitted_by_name:
				raise PermissionError("Field unavailable")
			verified.append(permitted_by_name[fieldname])
		return tuple(verified)


def field_read_permission_guard(
	field_policies: FieldPolicyService | None = None,
) -> FieldReadPermissionGuard:
	"""Build the production field read-permission guard with its injected policy service."""
	active_policies = field_policy_service() if field_policies is None else field_policies
	return FieldReadPermissionGuard(active_policies)
