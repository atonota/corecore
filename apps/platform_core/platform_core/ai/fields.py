"""Work out which fields the user may read and write, assign per-field AI policies, and clean responses."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.privacy import masking

if TYPE_CHECKING:
	from frappe.model.meta import Meta

STANDARD_FIELDS = ("name", "owner", "creation", "modified", "modified_by", "docstatus", "idx")
FIELD_CATEGORIES = (
	"text",
	"number",
	"boolean",
	"choice",
	"temporal",
	"reference",
	"table",
	"structured",
	"attachment",
	"secret",
	"unknown",
)


@dataclass(frozen=True, slots=True)
class FieldTypeRule:
	"""Classification and default capabilities of one Frappe field type."""

	category: str
	read_capabilities: tuple[str, ...]
	write_capabilities: tuple[str, ...]
	approved: bool


@dataclass(frozen=True, slots=True)
class FieldAiPolicy:
	"""Effective AI policy assigned to one DocType field for the current request."""

	category: str
	capabilities: tuple[str, ...]
	approved: bool
	outbound_allowed: bool


_EDITABLE_TEXT_RULE = FieldTypeRule("text", ("read", "filter", "summarize"), ("draft",), True)
_READ_ONLY_TEXT_RULE = FieldTypeRule("text", ("read", "filter", "summarize"), (), True)
_NUMBER_RULE = FieldTypeRule("number", ("read", "filter", "aggregate"), ("calculate",), True)
_BOOLEAN_RULE = FieldTypeRule("boolean", ("read", "filter"), ("propose",), True)
_CHOICE_RULE = FieldTypeRule("choice", ("read", "filter", "classify"), ("propose",), True)
_TEMPORAL_RULE = FieldTypeRule("temporal", ("read", "filter"), ("propose",), True)
_REFERENCE_RULE = FieldTypeRule("reference", ("read", "filter"), ("propose",), True)
_TABLE_RULE = FieldTypeRule("table", ("read",), ("propose",), True)
_STRUCTURED_RULE = FieldTypeRule("structured", ("read",), ("propose",), True)
_ATTACHMENT_RULE = FieldTypeRule("attachment", ("read",), (), True)
_SECRET_RULE = FieldTypeRule("secret", (), (), False)
_UNKNOWN_RULE = FieldTypeRule("unknown", (), (), False)

DEFAULT_FIELD_TYPE_RULES: dict[str, FieldTypeRule] = {
	**dict.fromkeys(
		(
			"Data",
			"Small Text",
			"Text",
			"Long Text",
			"Text Editor",
			"Markdown Editor",
			"HTML Editor",
			"Code",
			"Autocomplete",
			"Phone",
			"Barcode",
			"Color",
			"Icon",
		),
		_EDITABLE_TEXT_RULE,
	),
	"Read Only": _READ_ONLY_TEXT_RULE,
	**dict.fromkeys(("Int", "Long Int", "Float", "Currency", "Percent", "Rating"), _NUMBER_RULE),
	"Check": _BOOLEAN_RULE,
	"Select": _CHOICE_RULE,
	**dict.fromkeys(("Date", "Datetime", "Time", "Duration"), _TEMPORAL_RULE),
	**dict.fromkeys(("Link", "Dynamic Link"), _REFERENCE_RULE),
	**dict.fromkeys(("Table", "Table MultiSelect"), _TABLE_RULE),
	"JSON": _STRUCTURED_RULE,
	**dict.fromkeys(("Attach", "Attach Image"), _ATTACHMENT_RULE),
	"Password": _SECRET_RULE,
}


class FieldTypeClassifier:
	"""Classify Frappe fields by fieldtype; unrecognized types fail closed as unknown."""

	def __init__(self, rules: dict[str, FieldTypeRule] | None = None):
		if rules is not None and not isinstance(rules, dict):
			raise TypeError("FieldTypeClassifier rules must be a dictionary.")
		self._rules = dict(DEFAULT_FIELD_TYPE_RULES if rules is None else rules)

	def classify(self, fieldtype: str | None) -> FieldTypeRule:
		if not isinstance(fieldtype, str):
			return _UNKNOWN_RULE
		cleaned_type = fieldtype.strip()
		if not cleaned_type:
			return _UNKNOWN_RULE
		return self._rules.get(cleaned_type, _UNKNOWN_RULE)


def _enabled(flag: object) -> bool:
	return flag is True or (type(flag) is int and flag == 1)


class SiteFieldApprovalPolicy:
	"""Resolve per-site DocType field approvals; undefined fields on governed DocTypes fail closed."""

	def __init__(self, config_reader=None):
		if config_reader is not None and not callable(config_reader):
			raise TypeError("SiteFieldApprovalPolicy config_reader must be callable.")
		self._config_reader = config_reader

	def _read_configured_policies(self) -> Any:
		if self._config_reader is not None:
			return self._config_reader()
		site_conf = getattr(frappe, "conf", None)
		if isinstance(site_conf, dict) or hasattr(site_conf, "get"):
			return site_conf.get("ai_field_policies")
		return None

	def grant(self, doctype: str, fieldname: str) -> tuple[bool, frozenset[str] | None]:
		configured = self._read_configured_policies()
		if configured is None:
			return True, None
		if not isinstance(configured, dict):
			return False, frozenset()
		if doctype in configured:
			doctype_policy = configured[doctype]
		elif "*" in configured:
			doctype_policy = configured["*"]
		else:
			return True, None
		return self._resolve_entry(doctype_policy, fieldname)

	@staticmethod
	def _resolve_entry(doctype_policy: Any, fieldname: str) -> tuple[bool, frozenset[str] | None]:
		if not isinstance(fieldname, str) or not fieldname:
			return False, frozenset()
		if isinstance(doctype_policy, (list, tuple, set, frozenset)):
			if all(isinstance(entry, str) for entry in doctype_policy) and fieldname in doctype_policy:
				return True, None
			return False, frozenset()
		if not isinstance(doctype_policy, dict) or fieldname not in doctype_policy:
			return False, frozenset()
		field_entry = doctype_policy[fieldname]
		if field_entry is True:
			return True, None
		if field_entry is False or field_entry is None:
			return False, frozenset()
		if isinstance(field_entry, (list, tuple, set, frozenset)):
			if not all(isinstance(cap, str) for cap in field_entry):
				return False, frozenset()
			allowed_caps = frozenset(field_entry)
			return bool(allowed_caps), allowed_caps
		if isinstance(field_entry, dict):
			if not _enabled(field_entry.get("approved", True)) or not _enabled(
				field_entry.get("outbound_allowed", True)
			):
				return False, frozenset()
			declared_caps = field_entry.get("capabilities")
			if declared_caps is None:
				return True, None
			if isinstance(declared_caps, (list, tuple, set, frozenset)) and all(
				isinstance(cap, str) for cap in declared_caps
			):
				allowed_caps = frozenset(declared_caps)
				return bool(allowed_caps), allowed_caps
		return False, frozenset()


class FieldPolicyService:
	"""Assign per-field AI capabilities and enforce fail-closed outbound transfer."""

	def __init__(self, classifier: FieldTypeClassifier, approvals: SiteFieldApprovalPolicy):
		if classifier is None or not callable(getattr(classifier, "classify", None)):
			raise TypeError("FieldPolicyService requires a classifier with classify(fieldtype).")
		if approvals is None or not callable(getattr(approvals, "grant", None)):
			raise TypeError("FieldPolicyService requires an approval policy with grant(doctype, fieldname).")
		self.classifier = classifier
		self.approvals = approvals

	def assign(
		self,
		doctype: str,
		field,
		*,
		can_read_field: bool,
		can_write_field: bool,
		write_open: bool = True,
	) -> FieldAiPolicy:
		if policy.is_secret_field(field):
			return FieldAiPolicy("secret", (), False, False)
		rule = self.classifier.classify(getattr(field, "fieldtype", None))
		if not rule.approved:
			return FieldAiPolicy(rule.category, (), False, False)
		if not _enabled(getattr(field, "ai_approved", True)) or not _enabled(
			getattr(field, "ai_outbound", True)
		):
			return FieldAiPolicy(rule.category, (), False, False)
		fieldname = getattr(field, "fieldname", None) or ""
		granted, cap_filter = self.approvals.grant(doctype, fieldname)
		if not granted:
			return FieldAiPolicy(rule.category, (), False, False)
		if not can_read_field:
			return FieldAiPolicy(rule.category, (), True, False)

		personal = is_personal(field)
		permitted_caps = [
			cap for cap in rule.read_capabilities if not (personal and cap in ("filter", "summarize"))
		]
		if can_write_field and write_open and not bool(getattr(field, "read_only", False)):
			permitted_caps.extend(rule.write_capabilities)
		if cap_filter is not None:
			permitted_caps = [cap for cap in permitted_caps if cap in cap_filter]
		if "read" not in permitted_caps:
			return FieldAiPolicy(rule.category, (), False, False)
		return FieldAiPolicy(rule.category, tuple(permitted_caps), True, True)

	def allows_outbound(self, doctype: str, field) -> bool:
		return self.assign(doctype, field, can_read_field=True, can_write_field=False).outbound_allowed

	def allows_write(self, doctype: str, field) -> bool:
		assigned = self.assign(doctype, field, can_read_field=True, can_write_field=True)
		rule = self.classifier.classify(getattr(field, "fieldtype", None))
		return bool(set(rule.write_capabilities).intersection(assigned.capabilities))


def field_policy_service() -> FieldPolicyService:
	"""Build the production field policy service with its injected collaborators."""
	return FieldPolicyService(FieldTypeClassifier(), SiteFieldApprovalPolicy())


WHOLE_NUMBER_TYPES = frozenset(("Int", "Long Int"))
DECIMAL_NUMBER_TYPES = frozenset(("Float", "Currency", "Percent"))
MAX_NUMBER_SCALE = 9


def _site_precision(field) -> int | None:
	"""The precision Frappe gives a decimal field. It reads the site's number settings."""
	from frappe.model.meta import get_field_precision

	return get_field_precision(field)


def _locale_number(raw_text: str, language_tag: str) -> Decimal:
	"""Read number text through the shell module's public API (CC-155).

	The import waits for the first call. The shell API loads the desk bootstrap with it.
	"""
	from platform_core.shell.api import parse_locale_number

	return parse_locale_number(raw_text, language_tag)


class NumberDraftBuilder:
	"""Turn a proposed number into an exact draft at the field's scale (CC-112).

	The value becomes a Decimal first. A float is read by its shortest text, so 12.555 stays 12.555.
	Number text is read in the language's format, so "12,50" is 12.50 in Turkish.
	A value with more decimals than the field keeps is refused. It is never rounded.
	"""

	def __init__(
		self,
		precision_reader: Callable[[Any], int | None] | None = None,
		number_parser: Callable[[str, str], Decimal] | None = None,
		language_tag: str = "tr-TR",
	):
		if precision_reader is not None and not callable(precision_reader):
			raise TypeError("NumberDraftBuilder precision_reader must be callable.")
		if number_parser is not None and not callable(number_parser):
			raise TypeError("NumberDraftBuilder number_parser must be callable.")
		self._precision_reader = precision_reader or _site_precision
		self._number_parser = number_parser or _locale_number
		self._language_tag = language_tag

	@staticmethod
	def handles(field) -> bool:
		fieldtype = getattr(field, "fieldtype", None)
		return fieldtype in WHOLE_NUMBER_TYPES or fieldtype in DECIMAL_NUMBER_TYPES

	def scale(self, field) -> int:
		"""Decimal places the field keeps. A whole number type keeps none."""
		if field.fieldtype in WHOLE_NUMBER_TYPES:
			return 0
		declared = getattr(field, "precision", None)
		if declared in (None, ""):
			declared = self._precision_reader(field)
		text = (
			str(declared).strip()
			if isinstance(declared, (int, str)) and not isinstance(declared, bool)
			else ""
		)
		places = int(text) if text.isascii() and text.isdigit() else -1
		if not 0 <= places <= MAX_NUMBER_SCALE:
			raise ToolDenied(
				"invalid_arguments",
				_("Field {0} has no valid precision.", context=CONTEXT).format(field.fieldname),
			)
		return places

	def to_decimal(self, field, proposed: Any) -> Decimal:
		"""The exact Decimal of the proposed value. The message never repeats the value."""
		amount = None
		if isinstance(proposed, bool):
			amount = None
		elif isinstance(proposed, Decimal):
			amount = proposed
		elif isinstance(proposed, int):
			amount = Decimal(proposed)
		elif isinstance(proposed, float):
			amount = Decimal(repr(proposed))
		elif isinstance(proposed, str):
			try:
				amount = self._number_parser(proposed, self._language_tag)
			except ValueError:
				amount = None
		if amount is None or not amount.is_finite():
			raise ToolDenied(
				"invalid_arguments",
				_("Field {0} takes a number.", context=CONTEXT).format(field.fieldname),
			)
		return amount

	def build(self, field, proposed: Any) -> int | str:
		"""The draft value: an int for a whole number field, exact text for a decimal field."""
		amount = self.to_decimal(field, proposed)
		places = self.scale(field)
		step = Decimal(1).scaleb(-places)
		try:
			exact = amount.quantize(step)
		except InvalidOperation:
			exact = None
		if exact is None or exact != amount:
			raise ToolDenied(
				"invalid_arguments",
				_(
					"Field {0} keeps {1} decimal places. The value has more. It was not rounded.",
					context=CONTEXT,
				).format(field.fieldname, places),
			)
		return int(exact) if places == 0 else format(exact, "f")


def number_draft_builder() -> NumberDraftBuilder:
	"""Build the production number draft builder with its injected collaborators."""
	return NumberDraftBuilder()


def number_drafts(
	meta: "Meta", proposed_values: dict[str, Any], builder: NumberDraftBuilder | None = None
) -> dict[str, Any]:
	"""Return the proposed values with every number field as its exact draft. Others stay."""
	builder = builder or number_draft_builder()
	drafted = {}
	for key, proposed in proposed_values.items():
		field = meta.get_field(key)
		if field is not None and proposed not in (None, "") and builder.handles(field):
			drafted[key] = builder.build(field, proposed)
		else:
			drafted[key] = proposed
	return drafted


def get_meta(doctype: str) -> "Meta":
	try:
		return frappe.get_meta(doctype)
	except frappe.DoesNotExistError:
		frappe.clear_messages()
		raise ToolDenied(
			"unknown_doctype", _("DocType {0} does not exist.", context=CONTEXT).format(doctype)
		) from None


def _permitted(meta: "Meta", ptype: str, parenttype: str | None) -> set[str]:
	"""Permitted field names. A child table field is also included by its permission level.

	Frappe's `get_permitted_fieldnames` function does not count table fields. A table field is
	permitted when its permission level is open to the user.
	"""
	names = set(meta.get_permitted_fieldnames(parenttype=parenttype, permission_type=ptype))
	if not meta.istable:
		levels = set(meta.get_permlevel_access(permission_type=ptype))
		names |= {field.fieldname for field in meta.get_table_fields() if (field.permlevel or 0) in levels}
	return names


def readable(meta: "Meta", parenttype: str | None = None) -> set[str]:
	"""Fields the user can read that are not secret and allow outbound AI transfer."""
	service = field_policy_service()
	doctype = getattr(meta, "name", "") or ""
	permitted = _permitted(meta, "read", parenttype)
	names = {
		field.fieldname
		for field in meta.fields
		if field.fieldname in permitted
		and not policy.is_secret_field(field)
		and service.allows_outbound(doctype, field)
	}
	return names | set(STANDARD_FIELDS)


def writable(meta: "Meta", parenttype: str | None = None) -> set[str]:
	"""Fields the user can write that are not secret and allow AI write proposals."""
	service = field_policy_service()
	doctype = getattr(meta, "name", "") or ""
	permitted = _permitted(meta, "write", parenttype)
	return {
		field.fieldname
		for field in meta.fields
		if field.fieldname in permitted
		and not policy.is_secret_field(field)
		and service.allows_write(doctype, field)
	}


def allows_report_column(source: "Meta", fieldname: str, fieldtype: str) -> bool:
	"""Whether a report column may leave to the model under the field AI policy."""
	service = field_policy_service()
	source_field = source.get_field(fieldname)
	if source_field is not None:
		return service.allows_outbound(getattr(source, "name", "") or "", source_field)
	if not isinstance(fieldname, str) or not fieldname.strip():
		return False
	granted, capabilities = service.approvals.grant(getattr(source, "name", "") or "", fieldname)
	if not granted or (capabilities is not None and "read" not in capabilities):
		return False
	cleaned_type = fieldtype.strip()
	if cleaned_type:
		return service.classifier.classify(cleaned_type).approved
	return True


def check_readable(meta: "Meta", fieldname: str) -> None:
	"""Refuse the call if the field cannot be read. Filter and sort fields pass through here too."""
	if fieldname in STANDARD_FIELDS:
		return
	field = meta.get_field(fieldname)
	if field is None or not fieldname.isidentifier():
		raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
	if policy.is_secret_field(field):
		raise ToolDenied("secret_field", _("Field {0} is secret.", context=CONTEXT).format(fieldname))
	if fieldname not in readable(meta):
		raise ToolDenied(
			"field_not_permitted", _("You may not read field {0}.", context=CONTEXT).format(fieldname)
		)


def is_personal(field) -> bool:
	"""Whether the field holds personal data by the shared masking dictionary (G-90)."""
	return masking.is_personal_field(field.fieldname, field.fieldtype, field.options)


def check_filterable(meta: "Meta", fieldname: str) -> None:
	"""Refuse a filter or sort on a field that cannot be read or that is masked.

	A filter on a masked field would still tell the client its raw value, one guess at a time.
	"""
	check_readable(meta, fieldname)
	field = meta.get_field(fieldname)
	if field is not None and is_personal(field):
		raise ToolDenied(
			"field_not_permitted",
			_("Field {0} holds personal data. It cannot filter or sort.", context=CONTEXT).format(fieldname),
		)


def check_not_masked(field, submitted: Any) -> None:
	"""Refuse to write the mask marker into a personal field. The client read only the marker."""
	if is_personal(field) and submitted == masking.REDACTED:
		raise ToolDenied(
			"invalid_arguments",
			_(
				"Field {0} shows a masked value. Send the real value or leave the field out.", context=CONTEXT
			).format(field.fieldname),
		)


def mask_row(row: dict[str, Any], meta: "Meta") -> dict[str, Any]:
	"""Mask the personal fields of a list row. Other values stay as they are."""
	return {
		key: masking.mask_value(cell)
		if (field := meta.get_field(key)) is not None and is_personal(field)
		else cell
		for key, cell in row.items()
	}


def clean(data: dict[str, Any], meta: "Meta", parenttype: str | None = None) -> dict[str, Any]:
	"""Keep only the readable fields in a record dict. Child tables are cleaned too.

	Frappe empties the value of a field with a high permission level but leaves the key.
	Here the key is removed too. Secret fields and internal keys are removed too.
	A personal field keeps its key and loses its value to the mask marker (G-90).
	"""
	allowed = readable(meta, parenttype)
	result = {}
	for key, value in data.items():
		field = meta.get_field(key)
		if key.startswith("_") or policy.is_secret_fieldname(key):
			continue
		if field is not None and key not in allowed:
			continue
		if (
			field is not None
			and field.fieldtype in ("Table", "Table MultiSelect")
			and isinstance(value, list)
		):
			if field.options in policy.READ_BLOCKED:
				continue
			child_meta = frappe.get_meta(field.options)
			value = [clean(row, child_meta, meta.name) if isinstance(row, dict) else row for row in value]
		result[key] = masking.mask_value(value) if field is not None and is_personal(field) else value
	return result


# CC-116: suggest one field value from a file attached to the record.
FILE_SUGGESTION_TYPES = frozenset({"Data", "Small Text", "Int", "Float", "Currency", "Date", "Datetime"})
# Frappe stores a Data field in varchar(140) unless the field sets its own length.
_FILE_TEXT_LENGTHS = {"Data": 140, "Small Text": 4096}


@dataclass(frozen=True, slots=True)
class FileExtractionRequest:
	"""What a permitted extractor receives: the target field and the file content only."""

	fieldname: str
	fieldtype: str
	file_name: str
	content: bytes | str


@dataclass(frozen=True, slots=True)
class FileValueSuggestion:
	"""One value for the target field and the page of the file it came from."""

	field: str
	suggested: Any
	page: int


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

	Only the target value and its page are taken from the extractor's answer. Everything else
	in the answer is dropped. File content and values are never logged.
	"""

	def __init__(self, extractor):
		if not callable(extractor):
			raise TypeError("FileValueExtractionService requires a callable extractor.")
		self._extractor = extractor

	def suggest(self, field, file_doc) -> FileValueSuggestion | None:
		fieldtype = getattr(field, "fieldtype", None)
		fieldname = getattr(field, "fieldname", None)
		if fieldtype not in FILE_SUGGESTION_TYPES or not isinstance(fieldname, str):
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} does not take file suggestions.", context=CONTEXT).format(fieldname or ""),
			)
		request = FileExtractionRequest(
			fieldname, fieldtype, getattr(file_doc, "file_name", "") or "", file_doc.get_content()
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
		return FileValueSuggestion(fieldname, field_value, page)
