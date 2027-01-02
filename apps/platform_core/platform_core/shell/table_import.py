# SPDX-License-Identifier: MIT
"""Check a table file against the fields of a document type before anything is written (CC-193).

A user sends the text of a table file, for example a CSV file saved by a spreadsheet program. The
preview reads it and answers three questions:

1. Which field does each column header belong to? A header matches the field label, the label in
   the user's language or the field name. The case rules of the session language apply.
2. Does each cell hold a value of the field's type? A wrong value is reported with its row number.
3. Which rows could be imported?

The preview never writes. It returns the checked rows and the errors. The caller writes the rows in
a later step, and only when the preview has no errors.

Row numbers count data rows. The first row under the header is row 1. Header errors use row 0.

The server checks the rights. The user needs the right to create records of the document type. A
column is accepted only if the user may write its field (its permission level).

CC-P331: the caller may send the bytes of the file instead of its text. The encoding is picked from a
fixed list (see `platform_core.shell.table_text`). Every cell is checked for text that was encoded as
UTF-8 twice, and a language field for an old language code. The repaired value is used in the row and
each repair is listed in `suggestions`, so the user sees what changed before the import.
"""

from __future__ import annotations

import base64
import csv
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

import frappe
from frappe import _

from platform_core.shell.metadata import user_writable_fieldnames
from platform_core.shell.session_locale import fold_search_text, parse_locale_number
from platform_core.shell.table_text import (
	DetectedText,
	LanguageTagRepair,
	MojibakeRepair,
	TextEncodingDetector,
	UnknownEncodingError,
)
from platform_core.upload_guard import content_problem

# A preview is meant for a file a person checks by eye. Bigger files go to a background import.
MAX_CONTENT_CHARS = 2_000_000
MAX_CONTENT_BYTES = 2_000_000
# Base64 needs 4 characters for each 3 bytes.
MAX_CONTENT_BASE64_CHARS = (MAX_CONTENT_BYTES + 2) // 3 * 4
# Frappe keeps languages in this document type. Its names are BCP 47 tags such as `tr` or `pt-BR`.
LANGUAGE_DOCTYPE = "Language"
MAX_ROWS = 5_000
DELIMITERS = ",;\t"

TEXT_TYPES = frozenset(
	(
		"Data",
		"Small Text",
		"Text",
		"Long Text",
		"Text Editor",
		"Markdown Editor",
		"Link",
		"Dynamic Link",
		"Read Only",
		"Phone",
		"Autocomplete",
		"Color",
	)
)
INT_TYPES = frozenset(("Int",))
DECIMAL_TYPES = frozenset(("Float", "Currency", "Percent"))
DATE_TYPES = frozenset(("Date",))
CHECK_TYPES = frozenset(("Check",))
SELECT_TYPES = frozenset(("Select",))
IMPORTABLE_TYPES = TEXT_TYPES | INT_TYPES | DECIMAL_TYPES | DATE_TYPES | CHECK_TYPES | SELECT_TYPES

CHECK_VALUES = {
	"1": 1,
	"0": 0,
	"evet": 1,
	"hayır": 0,  # noqa: RUF001 (Turkish word)
	"yes": 1,
	"no": 0,
	"true": 1,
	"false": 0,
}
TURKISH_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", re.ASCII)
ISO_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})", re.ASCII)
PLAIN_NUMBER = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?", re.ASCII)


@dataclass(frozen=True)
class ImportField:
	"""One field a column may fill."""

	fieldname: str
	label: str
	fieldtype: str
	required: bool = False
	options: tuple[str, ...] = ()
	aliases: tuple[str, ...] = ()
	# The field holds a language tag, so an old code such as `iw` is repaired to `he`.
	language: bool = False


class CellError(ValueError):
	"""A cell does not fit its field. The message is shown to the user."""


class TablePreview:
	"""Reads a table text and checks it against a fixed list of fields. It never writes."""

	def __init__(
		self,
		fields: Sequence[ImportField],
		language_tag: str = "tr-TR",
		mojibake: MojibakeRepair | None = None,
		language_tags: LanguageTagRepair | None = None,
	):
		self.fields = tuple(fields)
		self.language_tag = language_tag
		self.mojibake = mojibake or MojibakeRepair()
		self.language_tags = language_tags or LanguageTagRepair()
		self._suggestions: list[dict] = []
		self._by_header: dict[str, ImportField] = {}
		for field in self.fields:
			for name in (field.fieldname, field.label, *field.aliases):
				if name:
					self._by_header.setdefault(self._fold(name), field)

	def preview(self, content: str) -> dict:
		self._suggestions = []
		rows = self._read_rows(content)
		errors: list[dict] = []
		if not rows:
			errors.append(self._error(0, None, _("The file has no header row.")))
			return self._result([], [], errors)
		header = [self._repaired(0, None, title, title) for title in rows[0]]
		data_rows = rows[1:]
		if len(data_rows) > MAX_ROWS:
			errors.append(
				self._error(
					0,
					None,
					_("The file has more than {0} rows.").format(MAX_ROWS),
				)
			)
			return self._result([], [], errors)
		columns = self._map_header(header, errors)
		checked_rows = []
		for row_number, cells in enumerate(data_rows, start=1):
			if not any(cell.strip() for cell in cells):
				continue
			checked = self._check_row(row_number, cells, columns, errors)
			if checked is not None:
				checked_rows.append(checked)
		return self._result(columns, checked_rows, errors)

	def _read_rows(self, content: str) -> list[list[str]]:
		text = content.removeprefix("\ufeff")
		if not text.strip():
			return []
		# The header row picks the delimiter. Spreadsheets in Turkish save with ";", others with ",".
		header_line = text.splitlines()[0]
		counts = {mark: header_line.count(mark) for mark in DELIMITERS}
		delimiter = max(DELIMITERS, key=lambda mark: counts[mark])
		if not counts[delimiter]:
			# A single column. Its cells may hold any mark, for example "1.234,50".
			return [[line] for line in text.splitlines()]
		return list(csv.reader(io.StringIO(text), delimiter=delimiter))

	def _map_header(self, header: list[str], errors: list[dict]) -> list[ImportField | None]:
		columns: list[ImportField | None] = []
		seen: set[str] = set()
		for title in header:
			field = self._by_header.get(self._fold(title))
			if field is None:
				errors.append(self._error(0, title, _("No field matches the column {0}.").format(title)))
			elif field.fieldname in seen:
				errors.append(
					self._error(0, title, _("The field {0} has more than one column.").format(title))
				)
				field = None
			else:
				seen.add(field.fieldname)
			columns.append(field)
		for field in self.fields:
			if field.required and field.fieldname not in seen:
				errors.append(
					self._error(
						0,
						field.label,
						_("The required column {0} is missing.").format(field.label),
					)
				)
		return columns

	def _check_row(
		self, row_number: int, cells: list[str], columns: list[ImportField | None], errors: list[dict]
	) -> dict | None:
		if len(cells) > len(columns):
			errors.append(self._error(row_number, None, _("The row has more cells than the header.")))
			return None
		values: dict = {}
		valid = True
		for index, field in enumerate(columns):
			if field is None:
				continue
			raw = cells[index].strip() if index < len(cells) else ""
			raw = self._repaired(row_number, field.label, raw, None, field.language)
			try:
				values[field.fieldname] = self._convert(field, raw)
			except CellError as error:
				errors.append(self._error(row_number, field.label, str(error)))
				valid = False
		return {"row": row_number, "values": values} if valid else None

	def _repaired(
		self, row: int, column: str | None, raw: str, header: str | None, language: bool = False
	) -> str:
		"""The repaired cell text. Each change is listed as a suggestion."""
		cell_text = raw
		repaired = self.mojibake.repair(cell_text)
		if repaired != cell_text:
			self._suggest(row, column if header is None else repaired, "mojibake", cell_text, repaired)
			cell_text = repaired
		if language:
			tag = self.language_tags.repair(cell_text)
			if tag != cell_text:
				self._suggest(row, column, "language_tag", cell_text, tag)
				cell_text = tag
		return cell_text

	def _suggest(self, row: int, column: str | None, kind: str, original: str, suggested: str) -> None:
		self._suggestions.append(
			{"row": row, "column": column, "kind": kind, "original": original, "suggested": suggested}
		)

	def _convert(self, field: ImportField, raw: str):
		if not raw:
			if field.required:
				raise CellError(_("{0} must not be empty.").format(field.label))
			return None
		if field.fieldtype in INT_TYPES:
			number = self._number(field, raw)
			if number != number.to_integral_value():
				raise CellError(_("{0} must be a whole number.").format(field.label))
			return int(number)
		if field.fieldtype in DECIMAL_TYPES:
			return self._number(field, raw)
		if field.fieldtype in DATE_TYPES:
			return self._date(field, raw)
		if field.fieldtype in CHECK_TYPES:
			check_value = CHECK_VALUES.get(self._fold(raw))
			if check_value is None:
				raise CellError(_("{0} must be Yes or No.").format(field.label))
			return check_value
		if field.fieldtype in SELECT_TYPES:
			if raw not in field.options:
				raise CellError(_("{0} must be one of: {1}.").format(field.label, ", ".join(field.options)))
			return raw
		return raw

	def _number(self, field: ImportField, raw: str) -> Decimal:
		try:
			return parse_locale_number(raw, self.language_tag)
		except ValueError:
			pass
		# A language without its own number format, or a number with a single decimal point.
		if PLAIN_NUMBER.fullmatch(raw) and not self._uses_comma_decimals():
			try:
				return Decimal(raw)
			except InvalidOperation:
				pass
		raise CellError(_("{0} must be a number.").format(field.label))

	def _uses_comma_decimals(self) -> bool:
		try:
			parse_locale_number("0,5", self.language_tag)
		except ValueError:
			return False
		return True

	def _date(self, field: ImportField, raw: str) -> str:
		match = TURKISH_DATE.fullmatch(raw)
		parts = (match.group(3), match.group(2), match.group(1)) if match else None
		if parts is None:
			match = ISO_DATE.fullmatch(raw)
			parts = match.groups() if match else None
		try:
			if parts is None:
				raise ValueError
			return date(int(parts[0]), int(parts[1]), int(parts[2])).isoformat()
		except ValueError as error:
			raise CellError(_("{0} must be a date such as 13.11.2026.").format(field.label)) from error

	def _fold(self, text: str) -> str:
		return " ".join(fold_search_text(text or "", self.language_tag).split())

	@staticmethod
	def _error(row: int, column: str | None, message: str) -> dict:
		return {"row": row, "column": column, "message": message}

	def _result(self, columns: Iterable[ImportField | None], rows: list[dict], errors: list[dict]) -> dict:
		return {
			"columns": [field.fieldname if field else None for field in columns],
			"rows": rows,
			"errors": errors,
			"valid": not errors,
			"written": 0,
			"encoding": None,
			"suggestions": list(self._suggestions),
		}


def doctype_fields(doctype: str, user: str) -> list[ImportField]:
	"""Fields of the document type that the user may write and that a table cell can fill.

	The writable set comes from the shell metadata, the one permitted field source (CC-P756).
	"""
	meta = frappe.get_meta(doctype)
	writable = user_writable_fieldnames(meta, user)
	fields = []
	for docfield in meta.fields:
		if docfield.fieldtype not in IMPORTABLE_TYPES or docfield.fieldname not in writable:
			continue
		label = docfield.label or docfield.fieldname
		translated = _(label)
		options = tuple(
			option
			for option in (docfield.options or "").split("\n")
			if docfield.fieldtype == "Select" and option
		)
		fields.append(
			ImportField(
				fieldname=docfield.fieldname,
				label=translated,
				fieldtype=docfield.fieldtype,
				required=bool(docfield.reqd),
				options=options,
				aliases=(label,) if translated != label else (),
				language=docfield.fieldtype == "Link" and docfield.options == LANGUAGE_DOCTYPE,
			)
		)
	return fields


def session_language_tag() -> str:
	language = (getattr(frappe.local, "lang", None) or "tr").replace("_", "-")
	return "tr-TR" if language.split("-")[0] == "tr" else language


def preview_table(
	doctype: str,
	content: str | None,
	user: str,
	*,
	content_base64: str | None = None,
	encoding: str | None = None,
) -> dict:
	"""Check a table file for the document type. Returns the checked rows and errors. Writes nothing.

	The caller sends either the text (`content`) or the bytes in base64 (`content_base64`). For bytes
	the encoding is detected, or `encoding` names the one the user chose.
	The endpoint `platform_core.api.table_import.preview_table` checks the create permission first.
	"""
	if (content is None) == (content_base64 is None):
		frappe.throw(_("Send the table either as text or as file bytes."), frappe.ValidationError)
	detected = None
	if content_base64 is not None:
		detected = decode_table_bytes(content_base64, encoding)
		content = detected.text
	if not isinstance(content, str):
		frappe.throw(_("Send the table as text."), frappe.ValidationError)
	if len(content) > MAX_CONTENT_CHARS:
		frappe.throw(_("The table file is too large to preview."), frappe.ValidationError)
	preview = TablePreview(doctype_fields(doctype, user), session_language_tag()).preview(content)
	if detected is not None:
		preview["encoding"] = detected.as_dict()
		if not detected.certain:
			message = _("The text encoding of the file is not certain. Choose one of the encodings shown.")
			preview["errors"].insert(0, TablePreview._error(0, None, message))
			preview["valid"] = False
	return {"doctype": doctype, **preview}


def decode_table_bytes(content_base64: str, encoding: str | None = None) -> DetectedText:
	"""The text of the file bytes. Refuses programs, markup and bytes that fit no encoding."""
	if not isinstance(content_base64, str) or (encoding is not None and not isinstance(encoding, str)):
		frappe.throw(_("Send the file bytes as base64 text."), frappe.ValidationError)
	if len(content_base64) > MAX_CONTENT_BASE64_CHARS:
		frappe.throw(_("The table file is too large to preview."), frappe.ValidationError)
	try:
		raw = base64.b64decode(content_base64, validate=True)
	except ValueError:  # binascii.Error is a ValueError.
		frappe.throw(_("The file bytes are not valid base64."), frappe.ValidationError)
	if len(raw) > MAX_CONTENT_BYTES:
		frappe.throw(_("The table file is too large to preview."), frappe.ValidationError)
	# The same check as for an upload: a program or a web page renamed to a table file is refused.
	if content_problem("table.csv", raw) is not None:
		frappe.throw(_("The file is not a table file."), frappe.ValidationError)
	try:
		return TextEncodingDetector().decode(raw, encoding or None)
	except UnknownEncodingError:
		frappe.throw(
			_("The file cannot be read in the chosen or any supported text encoding."),
			frappe.ValidationError,
		)
