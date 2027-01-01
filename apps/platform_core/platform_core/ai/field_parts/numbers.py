# SPDX-License-Identifier: MIT
"""Number drafts: locale-aware parsing and precision checks for numeric fields."""

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from frappe import _

from platform_core.ai.errors import CONTEXT, ToolDenied

if TYPE_CHECKING:
	from frappe.model.meta import Meta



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
