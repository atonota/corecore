"""Work out which fields the user may read and write, assign per-field AI policies, and clean responses."""

import json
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

	def allows_summary(self, meta: "Meta", field) -> bool:
		assigned = self.assign(
			meta.name,
			field,
			can_read_field=field.fieldname in _permitted(meta, "read", None),
			can_write_field=False,
		)
		return assigned.outbound_allowed and "summarize" in assigned.capabilities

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


REFERENCE_FIELD_TYPES = ("Link", "Dynamic Link")
REFERENCE_SCHEMA_TARGETS = frozenset({"DocType"})
DEFAULT_CANDIDATE_LIMIT = 20
MAX_REFERENCE_CONTEXT_CHARS = 280
REFERENCE_ROUTE_CONFIG_KEY = "ai_reference_suggestion_route"


@dataclass(frozen=True, slots=True)
class ReferenceCandidate:
	"""One accessible target record found on the current company site."""

	record_id: str
	label: str = ""


@dataclass(frozen=True, slots=True)
class ReferenceSuggestion:
	"""Server-validated record suggestion constrained to accessible candidates."""

	fieldname: str
	target_doctype: str
	record_id: str
	candidates: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CellAddress:
	"""One child table cell fixed by identity: table field, row `name` and child field."""

	table: str
	row: str
	field: str


@dataclass(frozen=True, slots=True)
class CellReferenceSuggestion:
	"""Server-validated record suggestion bound to one child table row by its identity."""

	table: str
	row: str
	idx: int | None
	fieldname: str
	target_doctype: str
	record_id: str
	candidates: tuple[str, ...]


def _find_row(doc, table_fieldname: str, row_name: Any):
	"""Find the current child row by its `name`. The row position is never used."""
	if not isinstance(row_name, str) or not row_name.strip():
		return None
	rows = _read_doc_attribute(doc, table_fieldname)
	if not isinstance(rows, (list, tuple)):
		return None
	return next((row for row in rows if _read_doc_attribute(row, "name") == row_name), None)


def row_position(row) -> int | None:
	position = _read_doc_attribute(row, "idx")
	return position if type(position) is int else None


def _read_doc_attribute(doc, fieldname: str) -> Any:
	getter = getattr(doc, "get", None)
	if callable(getter):
		return getter(fieldname)
	return getattr(doc, fieldname, None)


def _find_meta_field(meta, fieldname: str):
	finder = getattr(meta, "get_field", None)
	if callable(finder):
		return finder(fieldname)
	return next(
		(entry for entry in getattr(meta, "fields", ()) if getattr(entry, "fieldname", None) == fieldname),
		None,
	)


def _can_read_target_record(target_doctype: str, record_id: str) -> bool:
	flags = getattr(frappe, "flags", None)
	previous_mute = getattr(flags, "mute_messages", False) if flags is not None else False
	if flags is not None:
		flags.mute_messages = True
	try:
		session = getattr(frappe, "session", None)
		current_user = getattr(session, "user", None)
		return bool(frappe.has_permission(target_doctype, "read", doc=record_id, user=current_user))
	finally:
		if flags is not None:
			flags.mute_messages = previous_mute


class ReferenceCandidateFinder:
	"""Find accessible target records on the current site for a Link or Dynamic Link field."""

	def __init__(self, field_policies: FieldPolicyService, max_candidates: int = DEFAULT_CANDIDATE_LIMIT):
		if field_policies is None or not callable(getattr(field_policies, "allows_outbound", None)):
			raise TypeError("ReferenceCandidateFinder requires a FieldPolicyService.")
		if type(max_candidates) is not int or max_candidates < 1:
			raise ValueError("max_candidates must be a positive integer.")
		self.field_policies = field_policies
		self.max_candidates = max_candidates

	def resolve_target_doctype(
		self, doc, source_meta: "Meta", field, parenttype: str | None = None
	) -> str | None:
		fieldtype = getattr(field, "fieldtype", None)
		if fieldtype not in REFERENCE_FIELD_TYPES:
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} is not a reference field.", context=CONTEXT).format(
					getattr(field, "fieldname", "")
				),
			)
		options = getattr(field, "options", None)
		if not isinstance(options, str) or not options.strip():
			return None
		if fieldtype == "Link":
			target_doctype = options.strip()
		else:
			type_fieldname = options.strip()
			if type_fieldname not in readable(source_meta, parenttype):
				return None
			raw_target = _read_doc_attribute(doc, type_fieldname)
			if not isinstance(raw_target, str) or not raw_target.strip():
				return None
			target_doctype = raw_target.strip()
		if target_doctype in policy.READ_BLOCKED or target_doctype in REFERENCE_SCHEMA_TARGETS:
			return None
		return target_doctype

	def find(
		self, doc, source_meta: "Meta", field, parenttype: str | None = None
	) -> tuple[str | None, tuple[ReferenceCandidate, ...]]:
		target_doctype = self.resolve_target_doctype(doc, source_meta, field, parenttype)
		if not target_doctype:
			return None, ()
		try:
			target_meta = get_meta(target_doctype)
		except ToolDenied:
			return None, ()
		if getattr(target_meta, "istable", False) or not frappe.has_permission(target_doctype, "read"):
			return target_doctype, ()
		if getattr(target_meta, "issingle", False):
			if _can_read_target_record(target_doctype, target_doctype):
				return target_doctype, (ReferenceCandidate(target_doctype),)
			return target_doctype, ()

		title_fieldname = getattr(target_meta, "title_field", None)
		include_title = False
		if isinstance(title_fieldname, str) and title_fieldname and title_fieldname != "name":
			title_field = _find_meta_field(target_meta, title_fieldname)
			if (
				title_field is not None
				and title_fieldname in readable(target_meta)
				and not policy.is_secret_field(title_field)
				and not is_personal(title_field)
				and self.field_policies.allows_outbound(target_doctype, title_field)
			):
				include_title = True
		wanted_fields = ["name", title_fieldname] if include_title else ["name"]
		rows = frappe.get_list(
			target_doctype,
			fields=wanted_fields,
			order_by="modified desc, name asc",
			limit_page_length=self.max_candidates,
		)
		candidates: list[ReferenceCandidate] = []
		seen_ids: set[str] = set()
		for row in (rows or ())[: self.max_candidates]:
			record_id = row.get("name") if isinstance(row, dict) else getattr(row, "name", None)
			if not isinstance(record_id, str) or not record_id.strip() or record_id in seen_ids:
				continue
			if not _can_read_target_record(target_doctype, record_id):
				continue
			seen_ids.add(record_id)
			label = ""
			if include_title:
				raw_label = (
					row.get(title_fieldname)
					if isinstance(row, dict)
					else getattr(row, title_fieldname, None)
				)
				if isinstance(raw_label, str) and raw_label.strip():
					label = raw_label.strip()[:MAX_REFERENCE_CONTEXT_CHARS]
			candidates.append(ReferenceCandidate(record_id=record_id, label=label))
		return target_doctype, tuple(candidates)


class ReferenceSelector:
	"""Interface for choosing one record identifier from server-approved candidates."""

	def select(
		self,
		*,
		doctype: str,
		fieldname: str,
		target_doctype: str,
		candidates: tuple[ReferenceCandidate, ...],
		context: dict[str, Any],
	) -> str | None:
		raise NotImplementedError


class GatewayReferenceSelector(ReferenceSelector):
	"""Ask the tenant model gateway to pick one record from the allowed candidate set."""

	def __init__(self, route: str, complete_fn=None):
		if not isinstance(route, str) or not route.strip():
			raise ValueError("GatewayReferenceSelector requires a non-empty route.")
		if complete_fn is not None and not callable(complete_fn):
			raise TypeError("GatewayReferenceSelector complete_fn must be callable.")
		self.route = route.strip()
		self._complete_fn = complete_fn

	def select(
		self,
		*,
		doctype: str,
		fieldname: str,
		target_doctype: str,
		candidates: tuple[ReferenceCandidate, ...],
		context: dict[str, Any],
	) -> str | None:
		if not candidates:
			return None
		complete_fn = self._complete_fn
		if complete_fn is None:
			from platform_core.model_gateway import api as gateway_api

			complete_fn = gateway_api.complete
		allowed_ids = [candidate.record_id for candidate in candidates]
		selection_schema = {
			"type": "object",
			"additionalProperties": False,
			"required": ["record"],
			"properties": {
				"record": {
					"type": "string",
					"enum": allowed_ids,
				}
			},
		}
		candidate_entries = [
			{"record": candidate.record_id, "label": candidate.label}
			if candidate.label
			else {"record": candidate.record_id}
			for candidate in candidates
		]
		prompt_payload = json.dumps(
			{
				"doctype": doctype,
				"field": fieldname,
				"target_doctype": target_doctype,
				"context": context,
				"candidates": candidate_entries,
			},
			ensure_ascii=False,
		)
		messages = [
			{
				"role": "system",
				"content": (
					"Select the most suitable target record for the field strictly from the "
					"provided candidates list. Reply with JSON matching the schema."
				),
			},
			{"role": "user", "content": prompt_payload},
		]
		response = complete_fn(self.route, messages, schema=selection_schema, limit=128)
		if not isinstance(response, dict):
			return None
		raw_text = response.get("text")
		if not isinstance(raw_text, str) or not raw_text.strip():
			return None
		cleaned = raw_text.strip()
		try:
			parsed = json.loads(cleaned)
		except ValueError:
			return cleaned
		if isinstance(parsed, dict):
			chosen = parsed.get("record")
			return chosen.strip() if isinstance(chosen, str) and chosen.strip() else None
		if isinstance(parsed, str) and parsed.strip():
			return parsed.strip()
		return None


class ReferenceSuggestionService:
	"""Find accessible candidates on the server and constrain AI selection to those candidates."""

	def __init__(
		self,
		field_policies: FieldPolicyService,
		candidate_finder: ReferenceCandidateFinder,
		selector: ReferenceSelector | None,
	):
		if field_policies is None or not callable(getattr(field_policies, "assign", None)):
			raise TypeError("ReferenceSuggestionService requires a FieldPolicyService.")
		if candidate_finder is None or not callable(getattr(candidate_finder, "find", None)):
			raise TypeError("ReferenceSuggestionService requires a ReferenceCandidateFinder.")
		if selector is not None and not callable(getattr(selector, "select", None)):
			raise TypeError("ReferenceSuggestionService selector must define select(...).")
		self.field_policies = field_policies
		self.candidate_finder = candidate_finder
		self.selector = selector

	def _authorize_parent(self, doc) -> tuple[str, "Meta"]:
		session_user = getattr(getattr(frappe, "session", None), "user", None)
		if not session_user or session_user == "Guest":
			raise ToolDenied("permission", _("Authentication required", context=CONTEXT))
		doctype = getattr(doc, "doctype", None)
		if not isinstance(doctype, str) or not doctype:
			raise ToolDenied("invalid_arguments", _("Invalid document.", context=CONTEXT))
		if doctype in policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES:
			raise ToolDenied(
				"blocked_doctype",
				_("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype),
			)
		if not frappe.has_permission(doctype, ptype="read", doc=doc) or not frappe.has_permission(
			doctype, ptype="write", doc=doc
		):
			raise ToolDenied(
				"permission", _("You do not have permission for this action.", context=CONTEXT)
			)
		source_meta = get_meta(doctype)
		if (
			policy.is_closed_by_app(doctype)
			or policy.is_framework_doctype(source_meta)
			or getattr(source_meta, "istable", False)
		):
			raise ToolDenied(
				"blocked_doctype",
				_("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype),
			)
		return doctype, source_meta

	def _authorize_reference_field(
		self, source_meta: "Meta", fieldname: str, parenttype: str | None = None
	) -> Any:
		if not isinstance(fieldname, str) or not fieldname.isidentifier():
			raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
		source_field = _find_meta_field(source_meta, fieldname)
		if source_field is None:
			raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
		if policy.is_secret_field(source_field):
			raise ToolDenied("secret_field", _("Field {0} is secret.", context=CONTEXT).format(fieldname))
		if getattr(source_field, "fieldtype", None) not in REFERENCE_FIELD_TYPES:
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} is not a reference field.", context=CONTEXT).format(fieldname),
			)
		if (
			bool(getattr(source_field, "hidden", False))
			or bool(getattr(source_field, "read_only", False))
			or is_personal(source_field)
		):
			raise ToolDenied(
				"field_not_permitted", _("You may not write field {0}.", context=CONTEXT).format(fieldname)
			)
		assigned = self.field_policies.assign(
			getattr(source_meta, "name", "") or "",
			source_field,
			can_read_field=fieldname in readable(source_meta, parenttype),
			can_write_field=fieldname in writable(source_meta, parenttype),
			write_open=True,
		)
		if not assigned.outbound_allowed or "propose" not in assigned.capabilities:
			raise ToolDenied(
				"field_not_permitted", _("You may not write field {0}.", context=CONTEXT).format(fieldname)
			)
		return source_field

	def _authorize_field(self, doc, fieldname: str) -> tuple[str, "Meta", Any]:
		doctype, source_meta = self._authorize_parent(doc)
		return doctype, source_meta, self._authorize_reference_field(source_meta, fieldname)

	def _authorize_cell(self, doc, cell: "CellAddress") -> tuple[str, "Meta", Any, Any]:
		"""Authorize one child table cell and find its row by the row identity, never by position."""
		if not isinstance(cell, CellAddress):
			raise ToolDenied("invalid_arguments", _("Invalid table cell.", context=CONTEXT))
		doctype, parent_meta = self._authorize_parent(doc)
		table_fieldname = cell.table
		if not isinstance(table_fieldname, str) or not table_fieldname.isidentifier():
			raise ToolDenied(
				"invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(table_fieldname)
			)
		table_field = _find_meta_field(parent_meta, table_fieldname)
		if table_field is None or getattr(table_field, "fieldtype", None) != "Table":
			raise ToolDenied(
				"invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(table_fieldname)
			)
		child_doctype = getattr(table_field, "options", None)
		if (
			not isinstance(child_doctype, str)
			or not child_doctype.strip()
			or child_doctype in policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES
			or bool(getattr(table_field, "hidden", False))
			or bool(getattr(table_field, "read_only", False))
			or table_fieldname not in readable(parent_meta)
			or table_fieldname not in writable(parent_meta)
		):
			raise ToolDenied(
				"field_not_permitted",
				_("You may not write field {0}.", context=CONTEXT).format(table_fieldname),
			)
		child_meta = get_meta(child_doctype.strip())
		if not getattr(child_meta, "istable", False):
			raise ToolDenied(
				"field_not_permitted",
				_("You may not write field {0}.", context=CONTEXT).format(table_fieldname),
			)
		child_field = self._authorize_reference_field(child_meta, cell.field, doctype)
		row = _find_row(doc, table_fieldname, cell.row)
		if row is None:
			raise ToolDenied("not_found", _("The table row no longer exists.", context=CONTEXT))
		return doctype, child_meta, child_field, row

	def _outbound_context(
		self, doc, source_meta: "Meta", excluded_fieldname: str, parenttype: str | None = None
	) -> dict[str, Any]:
		allowed_fields = readable(source_meta, parenttype) - set(STANDARD_FIELDS) - {excluded_fieldname}
		context_fields: dict[str, Any] = {}
		for entry in getattr(source_meta, "fields", ()):
			entry_name = getattr(entry, "fieldname", None)
			if (
				not entry_name
				or entry_name not in allowed_fields
				or bool(getattr(entry, "hidden", False))
				or policy.is_secret_field(entry)
				or is_personal(entry)
				or getattr(entry, "fieldtype", None)
				in ("Table", "Table MultiSelect", "Attach", "Attach Image")
			):
				continue
			raw_entry = _read_doc_attribute(doc, entry_name)
			if raw_entry is None or raw_entry == "":
				continue
			if isinstance(raw_entry, str):
				context_fields[entry_name] = raw_entry[:MAX_REFERENCE_CONTEXT_CHARS]
			elif isinstance(raw_entry, (int, float, bool)):
				context_fields[entry_name] = raw_entry
		return context_fields

	def accessible_candidates(
		self, doc, fieldname: str
	) -> tuple[str | None, tuple[ReferenceCandidate, ...]]:
		_doctype, source_meta, source_field = self._authorize_field(doc, fieldname)
		return self.candidate_finder.find(doc, source_meta, source_field)

	def suggest(self, doc, fieldname: str) -> ReferenceSuggestion | None:
		doctype, source_meta, source_field = self._authorize_field(doc, fieldname)
		target_doctype, candidates = self.candidate_finder.find(doc, source_meta, source_field)
		if not target_doctype or not candidates or self.selector is None:
			return None
		context_fields = self._outbound_context(doc, source_meta, fieldname)
		try:
			chosen = self.selector.select(
				doctype=doctype,
				fieldname=fieldname,
				target_doctype=target_doctype,
				candidates=candidates,
				context=context_fields,
			)
		except TimeoutError:
			return None
		allowed_ids = tuple(candidate.record_id for candidate in candidates)
		if not isinstance(chosen, str) or chosen not in allowed_ids:
			return None
		# Re-check permissions on both source field and target record after the model call.
		self._authorize_field(doc, fieldname)
		if not frappe.has_permission(target_doctype, "read") or not _can_read_target_record(
			target_doctype, chosen
		):
			return None
		return ReferenceSuggestion(
			fieldname=fieldname,
			target_doctype=target_doctype,
			record_id=chosen,
			candidates=allowed_ids,
		)

	def accessible_cell_candidates(
		self, doc, cell: "CellAddress"
	) -> tuple[str | None, tuple[ReferenceCandidate, ...], Any]:
		"""Return the target DocType, the allowed candidates and the current row of one cell."""
		doctype, child_meta, child_field, row = self._authorize_cell(doc, cell)
		target_doctype, candidates = self.candidate_finder.find(row, child_meta, child_field, doctype)
		return target_doctype, candidates, row

	def suggest_cell(self, doc, cell: "CellAddress") -> CellReferenceSuggestion | None:
		"""Suggest a record for one child table cell and bind the answer to the same row identity."""
		doctype, child_meta, child_field, row = self._authorize_cell(doc, cell)
		target_doctype, candidates = self.candidate_finder.find(row, child_meta, child_field, doctype)
		if not target_doctype or not candidates or self.selector is None:
			return None
		context_fields = self._outbound_context(row, child_meta, cell.field, doctype)
		try:
			chosen = self.selector.select(
				doctype=doctype,
				fieldname=f"{cell.table}.{cell.field}",
				target_doctype=target_doctype,
				candidates=candidates,
				context=context_fields,
			)
		except TimeoutError:
			return None
		allowed_ids = tuple(candidate.record_id for candidate in candidates)
		if not isinstance(chosen, str) or chosen not in allowed_ids:
			return None
		# The rows may have moved or gone during the model call. Find the row again by its identity.
		# The caller must pass the server copy of the parent; `preview` then rejects a changed version.
		_doctype, child_meta, child_field, current_row = self._authorize_cell(doc, cell)
		if (
			self.candidate_finder.resolve_target_doctype(current_row, child_meta, child_field, doctype)
			!= target_doctype
		):
			return None
		if not frappe.has_permission(target_doctype, "read") or not _can_read_target_record(
			target_doctype, chosen
		):
			return None
		return CellReferenceSuggestion(
			table=cell.table,
			row=cell.row,
			idx=row_position(current_row),
			fieldname=cell.field,
			target_doctype=target_doctype,
			record_id=chosen,
			candidates=allowed_ids,
		)


def site_reference_selector() -> GatewayReferenceSelector | None:
	"""Return the site's configured gateway selector, or None when no route is set."""
	site_conf = getattr(frappe, "conf", None)
	route = site_conf.get(REFERENCE_ROUTE_CONFIG_KEY) if hasattr(site_conf, "get") else None
	if isinstance(route, str) and route.strip():
		return GatewayReferenceSelector(route)
	return None


def reference_suggestion_service(
	selector: ReferenceSelector | None = None,
) -> ReferenceSuggestionService:
	"""Build the production reference suggestion service with its injected collaborators."""
	policies = field_policy_service()
	finder = ReferenceCandidateFinder(policies)
	active_selector = site_reference_selector() if selector is None else selector
	return ReferenceSuggestionService(policies, finder, active_selector)
