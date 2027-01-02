"""Work out which fields the user may read and write, assign per-field AI policies, and clean responses.

This module is the public entry point. The work lives in `platform_core.ai.field_parts`, one part per
responsibility. Every name the parts define is importable from here, so callers keep using
`platform_core.ai.fields`.
"""

import json
import re
import sys as _sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from types import ModuleType as _ModuleType
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.source_reason import cited_reason
from platform_core.privacy import masking

_PART_NAMES = (
	"meta",
	"type_policy",
	"access",
	"numbers",
	"options",
	"text",
	"references",
	"changes",
	"sources",
	"extraction",
)
_PART_PREFIX = "platform_core.ai.field_parts."
# Loading this module again, for example against another framework stand-in, loads the parts again too.
for _part_name in _PART_NAMES:
	_sys.modules.pop(_PART_PREFIX + _part_name, None)

from platform_core.ai.field_parts.access import (
	allows_report_column,
	check_filterable,
	check_not_masked,
	check_readable,
	clean,
	mask_row,
	readable,
	writable,
)
from platform_core.ai.field_parts.changes import (
	CHANGE_ACCEPTED,
	CHANGE_PENDING,
	CHANGE_REJECTED,
	CHANGE_STATUSES,
	FIELD_CHANGE_TOOL,
	MAX_CHANGE_FIELDS,
	MAX_CHANGE_TEXT,
	MODEL_VERSION_PATTERN,
	MODEL_VERSION_UNKNOWN,
	REJECT_REASON_UNSPECIFIED,
	REJECT_REASONS,
	SCALAR_CHANGE_CATEGORIES,
	FieldChangeApprovalService,
	decide_field_changes,
	field_change_approval_service,
	offer_field_changes,
	record_field_decision,
	save_field_changes,
)
from platform_core.ai.field_parts.extraction import (
	_ASCII_DECIMAL,
	_DEFAULT_EXTRACTOR,
	CONFIDENCE_THRESHOLDS_CONFIG_KEY,
	DEFAULT_MIN_CONFIDENCE,
	EXTRACTION_CATEGORIES,
	EXTRACTION_ROUTE_CONFIG_KEY,
	MAX_CONFIDENCE_BOUND,
	MAX_EXTRACTED_TEXT_CHARS,
	MAX_EXTRACTION_INPUT_CHARS,
	MIN_CONFIDENCE_BOUND,
	SINGLE_LINE_DATA_LIMIT,
	FieldConfidenceThresholdPolicy,
	FieldExtractionOutcome,
	FieldExtractionService,
	FieldExtractor,
	GatewayFieldExtractor,
	_parse_percentage_decimal,
	_public_percentage,
	extract_field,
	field_extraction_service,
	site_field_extractor,
)
from platform_core.ai.field_parts.meta import (
	_masked,
	_permitted,
	get_meta,
	is_personal,
)
from platform_core.ai.field_parts.numbers import (
	DECIMAL_NUMBER_TYPES,
	MAX_NUMBER_SCALE,
	WHOLE_NUMBER_TYPES,
	NumberDraftBuilder,
	_locale_number,
	_site_precision,
	number_draft_builder,
	number_drafts,
)
from platform_core.ai.field_parts.options import (
	GatewayOptionSuggester,
	InvalidSelectOptionError,
	SelectOption,
	SelectOptionCatalog,
	SelectOptionService,
	_call_select_gateway,
	_read_select_route,
	_translate_option_label,
	select_option_service,
)
from platform_core.ai.field_parts.references import (
	DEFAULT_CANDIDATE_LIMIT,
	MAX_REFERENCE_CONTEXT_CHARS,
	REFERENCE_FIELD_TYPES,
	REFERENCE_ROUTE_CONFIG_KEY,
	REFERENCE_SCHEMA_TARGETS,
	CellAddress,
	CellReferenceSuggestion,
	GatewayReferenceSelector,
	ReferenceCandidate,
	ReferenceCandidateFinder,
	ReferenceSelector,
	ReferenceSuggestion,
	ReferenceSuggestionService,
	_can_read_target_record,
	_find_meta_field,
	_find_row,
	_read_doc_attribute,
	reference_suggestion_service,
	row_position,
	site_reference_selector,
)
from platform_core.ai.field_parts.sources import (
	_FILE_TEXT_LENGTHS,
	_REQUIRED_SOURCE_KEYS,
	_SOURCE_KEYS,
	FILE_SUGGESTION_TYPES,
	MAX_SOURCE_LABEL,
	MAX_SUGGESTION_SOURCES,
	FieldReadPermissionGuard,
	FileExtractionRequest,
	FileValueExtractionService,
	FileValueSuggestion,
	PermittedFieldSchema,
	SuggestionSourceVerifier,
	_file_denied,
	_file_value,
	_may_read_record,
	_readable_source_meta,
	_source_denied,
	_stored_record,
	attachment_readable,
	field_read_permission_guard,
	readable_attachment,
	source_link,
	suggestion_source_verifier,
)
from platform_core.ai.field_parts.text import (
	COMPLETION_CONTEXT_CHARS,
	COMPLETION_FIELD_TYPES,
	DEFAULT_TEXT_LENGTHS,
	MULTILINE_TEXT_TYPES,
	PLACEHOLDER_PATTERN,
	SUMMARY_LIMIT,
	CursorContext,
	FieldSummaryService,
	GatewayCompleter,
	PlaceholderGuard,
	TextCompletionService,
	site_completer,
	summarize_field,
)
from platform_core.ai.field_parts.type_policy import (
	_ATTACHMENT_RULE,
	_BOOLEAN_RULE,
	_CHOICE_RULE,
	_EDITABLE_TEXT_RULE,
	_NUMBER_RULE,
	_READ_ONLY_TEXT_RULE,
	_REFERENCE_RULE,
	_SECRET_RULE,
	_STRUCTURED_RULE,
	_TABLE_RULE,
	_TEMPORAL_RULE,
	_UNKNOWN_RULE,
	DEFAULT_FIELD_TYPE_RULES,
	FIELD_CATEGORIES,
	STANDARD_FIELDS,
	FieldAiPolicy,
	FieldPolicyService,
	FieldTypeClassifier,
	FieldTypeRule,
	SiteFieldApprovalPolicy,
	_enabled,
	field_policy_service,
)


class DateProposal:
	"""Interpret complete dates using the active site's numeric order or Turkish month names."""

	_months = "OCAK ŞUBAT MART NİSAN MAYIS HAZİRAN TEMMUZ AĞUSTOS EYLÜL EKİM KASIM ARALIK".split()

	def __init__(self, settings):
		self.date_format = settings("date_format") or "dd.mm.yyyy"

	def normalize(self, submitted_date: object) -> str:
		if isinstance(submitted_date, str):
			text = submitted_date.strip()
			try:
				if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
					return date.fromisoformat(text).isoformat()
				if match := re.fullmatch(r"([0-9]{1,2})\s+([^\s]+)\s+([0-9]{4})", text):
					day, month, year = match.groups()
					name = month.replace("i", "İ").upper()
					return date(int(year), self._months.index(name) + 1, int(day)).isoformat()
				order = re.split(r"[./-]", self.date_format.lower())
				if sorted(order) == ["dd", "mm", "yyyy"]:
					pattern = re.escape(self.date_format.lower()).replace("yyyy", "([0-9]{4})")
					pattern = pattern.replace("dd", "([0-9]{1,2})").replace("mm", "([0-9]{1,2})")
					if match := re.fullmatch(pattern, text):
						parts = dict(zip(order, map(int, match.groups()), strict=True))
						return date(parts["yyyy"], parts["mm"], parts["dd"]).isoformat()
			except ValueError:
				pass
		raise ToolDenied(
			"invalid_arguments",
			_("Please correct the date. Enter a valid day, month and year.", context=CONTEXT),
		)


_PARTS = tuple(_sys.modules[_PART_PREFIX + part_name] for part_name in _PART_NAMES)
_UNSET = object()


class _FieldsModule(_ModuleType):
	"""Pass a name bound again on this module on to every part that holds the same object.

	A caller or test that replaces `fields.frappe`, `fields._` or a helper such as
	`fields.record_field_decision` changes the behaviour of the part that uses it, as before the split.
	"""

	def __setattr__(self, name: str, bound_object: Any) -> None:
		current = self.__dict__.get(name, _UNSET)
		if current is not _UNSET:
			for part in _PARTS:
				if part.__dict__.get(name, _UNSET) is current:
					setattr(part, name, bound_object)
		super().__setattr__(name, bound_object)


_sys.modules[__name__].__class__ = _FieldsModule
