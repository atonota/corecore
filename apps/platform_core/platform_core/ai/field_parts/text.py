# SPDX-License-Identifier: MIT
"""Free text help: field summaries, placeholder guard and cursor completion."""

import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.privacy import masking

if TYPE_CHECKING:
	pass

from platform_core.ai.field_parts.meta import (
	_permitted,
	get_meta,
)
from platform_core.ai.field_parts.type_policy import (
	FieldPolicyService,
	field_policy_service,
)

MULTILINE_TEXT_TYPES = frozenset({"Small Text", "Text", "Long Text", "Text Editor", "Markdown Editor"})
SUMMARY_LIMIT = 4096


class FieldSummaryService:
	"""Summarise the selected text of one multi-line field. The record never changes.

	The provider is a model adapter: it takes one string and returns one string. It enforces its
	own timeout and raises `TimeoutError` when the time runs out. The service sends only the
	selected text, after masking, and only for a field whose AI policy allows `summarize`. The
	summary comes back in its own key. Nothing here saves the record or logs the text.
	"""

	def __init__(self, provider, policies: FieldPolicyService):
		if not callable(provider):
			raise TypeError("FieldSummaryService requires a callable provider.")
		if policies is None or not callable(getattr(policies, "assign", None)):
			raise TypeError("FieldSummaryService requires a field policy service.")
		self._provider = provider
		self._policies = policies

	def summarize(self, doc, fieldname: str, selection: tuple[int, int] | None = None) -> dict[str, Any]:
		self._check(doc, fieldname)
		text = self._selected_text(doc.get(fieldname), selection)
		reply = {"field": fieldname, "summary": None, "version": str(doc.modified)}
		if not text.strip():
			return dict(reply, status="empty")
		try:
			answer = self._provider(masking.mask_text(text))
		except TimeoutError:
			return dict(reply, status="timeout")
		# Access can change while the model works. Check it again before the answer leaves.
		self._check(doc, fieldname)
		if not isinstance(answer, str) or not answer.strip() or len(answer.strip()) > min(SUMMARY_LIMIT, len(text)):
			raise ToolDenied("protocol_error", _("The model returned no valid summary.", context=CONTEXT))
		return dict(reply, summary=answer.strip(), status="ready")

	def _check(self, doc, fieldname: str) -> None:
		doctype = getattr(doc, "doctype", None) or ""
		if frappe.session.user == "Guest" or doctype in policy.READ_BLOCKED:
			raise ToolDenied("field_not_permitted", _("You may not read field {0}.", context=CONTEXT).format(fieldname))
		if not frappe.has_permission(doctype, ptype="read", doc=doc):
			raise ToolDenied("field_not_permitted", _("You may not read field {0}.", context=CONTEXT).format(fieldname))
		meta = get_meta(doctype)
		field = meta.get_field(fieldname) if isinstance(fieldname, str) else None
		if field is None or field.fieldtype not in MULTILINE_TEXT_TYPES:
			raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
		if fieldname not in _permitted(meta, "read", None):
			raise ToolDenied("field_not_permitted", _("You may not read field {0}.", context=CONTEXT).format(fieldname))
		assigned = self._policies.assign(doctype, field, can_read_field=True, can_write_field=False)
		if not assigned.outbound_allowed or "summarize" not in assigned.capabilities:
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} is closed to summaries.", context=CONTEXT).format(fieldname),
			)

	@staticmethod
	def _selected_text(field_value: Any, selection: tuple[int, int] | None) -> str:
		text = field_value if isinstance(field_value, str) else ""
		if selection is None:
			return text
		if (
			not isinstance(selection, (tuple, list))
			or len(selection) != 2
			or not all(type(edge) is int for edge in selection)
			or not 0 <= selection[0] <= selection[1] <= len(text)
		):
			raise ToolDenied("invalid_arguments", _("The selection is outside the field.", context=CONTEXT))
		return text[selection[0] : selection[1]]


def summarize_field(doc, fieldname: str, provider, selection: tuple[int, int] | None = None) -> dict[str, Any]:
	"""Summarise the selected text of a multi-line field with the given model adapter."""
	return FieldSummaryService(provider, field_policy_service()).summarize(doc, fieldname, selection)


# Variables a translation must keep: {{ name }}, {name}, {0}, %(name)s and %s.
PLACEHOLDER_PATTERN = re.compile(
	r"\{\{\s*[A-Za-z_][\w.]*\s*\}\}|\{[A-Za-z_]\w*\}|\{\d+\}|%\([A-Za-z_]\w*\)[sdif]|%[sdif]"
)


class PlaceholderGuard:
	"""Mark the variables of a text and check that a translation keeps each one.

	A translation must hold every variable of the text as often as the text does, and no other
	variable. Otherwise the translation cannot be used. The error names no variable, so the
	field text never reaches a log.
	"""

	def __init__(self, pattern: re.Pattern[str] = PLACEHOLDER_PATTERN):
		self._pattern = pattern

	def mark(self, text: str) -> tuple[str, ...]:
		return tuple(found.group(0) for found in self._pattern.finditer(text))

	def keeps(self, keys: tuple[str, ...], translation: str) -> bool:
		return Counter(keys) == Counter(self.mark(translation))

	def check(self, keys: tuple[str, ...], translation: str) -> None:
		if not self.keeps(keys, translation):
			raise ToolDenied(
				"placeholder_mismatch",
				_(
					"The translation does not keep the variables of the text. It was not used.",
					context=CONTEXT,
				),
			)


# CC-111: one completion suggestion for free text at the cursor.
COMPLETION_CONTEXT_CHARS = 200
# Frappe stores a Data field in varchar(140) unless the field sets its own length.
DEFAULT_TEXT_LENGTHS = {"Data": 140, "Small Text": 4096, "Text": 4096}
COMPLETION_FIELD_TYPES = frozenset(DEFAULT_TEXT_LENGTHS)


@dataclass(frozen=True, slots=True)
class CursorContext:
	"""Text around the cursor that may go to the model, and the room left in the field."""

	before: str
	after: str
	room: int


class TextCompletionService:
	"""Ask the model for one completion at the cursor. The service never writes the record.

	The completer receives only the context window and the room left. It returns one string.
	A suggestion that does not fit the field's length is dropped as a whole, so no overflowing
	text can reach the record. Text values are never logged.
	"""

	def __init__(self, completer, window: int = COMPLETION_CONTEXT_CHARS):
		if not callable(completer):
			raise TypeError("TextCompletionService requires a callable completer.")
		if type(window) is not int or window < 1:
			raise ValueError("The context window must be a positive integer.")
		self._completer = completer
		self._window = window

	@staticmethod
	def max_length(field) -> int:
		fieldtype = getattr(field, "fieldtype", None)
		if fieldtype not in COMPLETION_FIELD_TYPES:
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} does not take text suggestions.", context=CONTEXT).format(
					getattr(field, "fieldname", "")
				),
			)
		declared = getattr(field, "length", 0)
		if type(declared) is int and 0 < declared:
			return min(declared, DEFAULT_TEXT_LENGTHS[fieldtype])
		return DEFAULT_TEXT_LENGTHS[fieldtype]

	def context(self, text: str, cursor: int, max_length: int) -> CursorContext:
		if not isinstance(text, str) or type(cursor) is not int or not 0 <= cursor <= len(text):
			raise ToolDenied("invalid_arguments", _("Invalid text or cursor.", context=CONTEXT))
		return CursorContext(
			text[max(0, cursor - self._window) : cursor],
			text[cursor : cursor + self._window],
			max(0, max_length - len(text)),
		)

	def suggest(self, field, text: str, cursor: int) -> str | None:
		"""Return one suggestion that fits the field, or None."""
		window = self.context(text, cursor, self.max_length(field))
		if window.room == 0 or not window.before.strip():
			return None
		try:
			suggestion = self._completer(window)
		except TimeoutError:
			return None
		if not isinstance(suggestion, str):
			return None
		suggestion = suggestion.rstrip()
		if not suggestion.strip() or len(suggestion) > window.room:
			return None
		if getattr(field, "fieldtype", None) == "Data" and any(ch in suggestion for ch in "\r\n"):
			return None
		if any(ord(ch) < 32 and ch not in "\r\n\t" for ch in suggestion):
			return None
		return suggestion


class GatewayCompleter:
	"""Send the cursor context to the site's completion route on the model gateway."""

	def __init__(self, route: str, complete=None):
		if not isinstance(route, str) or not route.strip():
			raise ValueError("A completion route is required.")
		self._route = route
		self._complete = complete

	def __call__(self, window: CursorContext) -> str | None:
		complete = self._complete
		if complete is None:
			from platform_core.model_gateway import api as gateway_api

			complete = gateway_api.complete
		system = (
			"Continue the user's text at the cursor. Reply with only the missing words. "
			f"Use at most {window.room} characters. Do not repeat the text."
		)
		user = f"<before>{window.before}</before><after>{window.after}</after>"
		# A refused call raises the gateway's own error. Nothing reaches the record.
		response = complete(
			self._route,
			[{"role": "system", "content": system}, {"role": "user", "content": user}],
			limit=min(256, max(1, window.room)),
		)
		return response.get("text") if isinstance(response, dict) else None


def site_completer():
	"""The production completer, or None when the site has no completion route."""
	route = (getattr(frappe, "conf", None) or {}).get("ai_text_completion_route")
	return GatewayCompleter(route) if isinstance(route, str) and route.strip() else None
