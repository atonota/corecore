"""Invoice export: identifiers leave as text, amounts leave as numbers (AJA-1760).

The input is the frozen invoice copy (`invoice`) of contracts/tax_result.openapi.json. An export
is a read: it writes no record and needs no idempotency key.

Two file formats exist. The file format alone picks the decimal separator. The interface
language is not an input, so it can never change an amount.

- `to_xlsx`: a spreadsheet. Text cells are inline strings, so "00123" keeps its zeros and no
  text can run as a formula. Amount cells are numbers with the "0.00" format.
- `to_csv`: `csv` uses a comma between columns and a dot in amounts. `csv_semicolon` uses a
  semicolon between columns and a comma in amounts.

The currency has its own column. An amount cell never carries a currency sign.

Amounts are decimal text and are copied, never recalculated. A float never takes part.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Mapping
from decimal import Decimal
from html import escape
from typing import Any

COLUMNS = (
	"row_type",
	"invoice_number",
	"issued_on",
	"line_id",
	"description",
	"tax_status",
	"reason_code",
	"tax_rate",
	"net",
	"tax",
	"gross",
	"currency",
)
AMOUNT_COLUMNS = ("net", "tax", "gross")

# file format -> (column delimiter, decimal separator)
CSV_FORMATS = {"csv": (",", "."), "csv_semicolon": (";", ",")}

_AMOUNT = re.compile(r"-?\d+\.\d{2}")
_RATE = re.compile(r"\d+(\.\d{1,4})?")
# With these statuses the tax is unknown, whatever amount the line carries.
_UNKNOWN_TAX_STATUSES = ("not_calculated", "service_unavailable")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# XML 1.0 allows no control character except tab, line feed and carriage return.
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


def _amount(money: Mapping[str, Any] | None, currency: str, where: str) -> Decimal:
	if money is None:
		# Unknown tax is not zero, and a line with unknown tax cannot be on an invoice.
		raise ValueError(f"{where}: the amount is unknown")
	raw = money["value"]
	if not isinstance(raw, str) or not _AMOUNT.fullmatch(raw):
		raise ValueError(f"{where}: the amount must be decimal text with two decimals")
	if money["currency"] != currency:
		raise ValueError(f"{where}: the currency differs from the invoice currency")
	return Decimal(raw)


def _rate(raw: Any, where: str) -> Decimal | None:
	if raw is None:
		return None
	if not isinstance(raw, str) or not _RATE.fullmatch(raw):
		raise ValueError(f"{where}: the rate must be decimal text")
	return Decimal(raw)


def _rows(invoice: Mapping[str, Any]) -> list[dict[str, str | Decimal | None]]:
	"""One row per line and one totals row. Text is `str`, a number is `Decimal`."""
	currency = invoice["currency"]
	shared = {
		"invoice_number": str(invoice["invoice_number"]),
		"issued_on": str(invoice["issued_on"]),
		"currency": currency,
	}
	rows: list[dict[str, str | Decimal | None]] = []
	for line in invoice["lines"]:
		where = f"line {line['line_id']!r}"
		if line["tax_status"] in _UNKNOWN_TAX_STATUSES:
			raise ValueError(f"{where}: the tax is unknown ({line['tax_status']})")
		rows.append(
			{
				**shared,
				"row_type": "line",
				"line_id": str(line["line_id"]),
				"description": str(line.get("description", "")),
				"tax_status": line["tax_status"],
				"reason_code": line["reason_code"],
				"tax_rate": _rate(line["tax_rate"], where),
				**{name: _amount(line[name], currency, f"{where} {name}") for name in AMOUNT_COLUMNS},
			}
		)
	totals = invoice["totals"]
	rows.append(
		{
			**shared,
			"row_type": "total",
			**{name: _amount(totals[name], currency, f"totals {name}") for name in AMOUNT_COLUMNS},
		}
	)
	return rows


def _plain(number: Decimal) -> str:
	return format(number, "f")


def to_csv(invoice: Mapping[str, Any], *, file_format: str = "csv") -> str:
	"""Return the invoice as CSV text. `file_format` picks the delimiter and the decimal separator."""
	if file_format not in CSV_FORMATS:
		raise ValueError(f"unknown file format: {file_format!r}")
	delimiter, decimal_separator = CSV_FORMATS[file_format]

	def cell(cell_value: str | Decimal | None) -> str:
		if cell_value is None:
			return ""
		if isinstance(cell_value, Decimal):
			return _plain(cell_value).replace(".", decimal_separator)
		# CSV has no cell types. The apostrophe stops a spreadsheet from running the text.
		return "'" + cell_value if cell_value.startswith(_FORMULA_START) else cell_value

	out = io.StringIO()
	writer = csv.writer(out, delimiter=delimiter, lineterminator="\r\n")
	writer.writerow(COLUMNS)
	for row in _rows(invoice):
		writer.writerow([cell(row.get(name)) for name in COLUMNS])
	return out.getvalue()


def _column_letters(index: int) -> str:
	letters = ""
	while index:
		index, rest = divmod(index - 1, 26)
		letters = chr(ord("A") + rest) + letters
	return letters


def _sheet_cell(reference: str, name: str, cell_value: str | Decimal | None) -> str:
	if cell_value is None:
		return ""
	if isinstance(cell_value, Decimal):
		style = ' s="1"' if name in AMOUNT_COLUMNS else ""
		return f'<c r="{reference}"{style}><v>{_plain(cell_value)}</v></c>'
	text = escape(_XML_FORBIDDEN.sub("", cell_value), quote=False)
	return f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006"
_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'

_STATIC_PARTS = {
	"[Content_Types].xml": (
		f'{_HEAD}<Types xmlns="{_PKG}/content-types">'
		'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
		'<Default Extension="xml" ContentType="application/xml"/>'
		f'<Override PartName="/xl/workbook.xml" ContentType="{_TYPE}.sheet.main+xml"/>'
		f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_TYPE}.worksheet+xml"/>'
		f'<Override PartName="/xl/styles.xml" ContentType="{_TYPE}.styles+xml"/>'
		"</Types>"
	),
	"_rels/.rels": (
		f'{_HEAD}<Relationships xmlns="{_PKG}/relationships">'
		f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>'
		"</Relationships>"
	),
	"xl/workbook.xml": (
		f'{_HEAD}<workbook xmlns="{_MAIN}" xmlns:r="{_REL}">'
		'<sheets><sheet name="Invoice" sheetId="1" r:id="rId1"/></sheets></workbook>'
	),
	"xl/_rels/workbook.xml.rels": (
		f'{_HEAD}<Relationships xmlns="{_PKG}/relationships">'
		f'<Relationship Id="rId1" Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/>'
		f'<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/>'
		"</Relationships>"
	),
	# Cell style 0 is the default. Cell style 1 uses the built-in number format 2, "0.00".
	"xl/styles.xml": (
		f'{_HEAD}<styleSheet xmlns="{_MAIN}">'
		'<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
		'<fills count="2"><fill><patternFill patternType="none"/></fill>'
		'<fill><patternFill patternType="gray125"/></fill></fills>'
		'<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
		'<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
		'<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
		'<xf numFmtId="2" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>'
		'<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
		"</styleSheet>"
	),
}


def to_xlsx(invoice: Mapping[str, Any]) -> bytes:
	"""Return the invoice as a spreadsheet file. The same invoice gives the same bytes."""
	table: list[Mapping[str, str | Decimal | None]] = [{name: name for name in COLUMNS}, *_rows(invoice)]
	sheet_rows = []
	for number, row in enumerate(table, start=1):
		cells = "".join(
			_sheet_cell(f"{_column_letters(index)}{number}", name, row.get(name))
			for index, name in enumerate(COLUMNS, start=1)
		)
		sheet_rows.append(f'<row r="{number}">{cells}</row>')
	sheet = f'{_HEAD}<worksheet xmlns="{_MAIN}"><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'

	out = io.BytesIO()
	with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
		for name, body in {**_STATIC_PARTS, "xl/worksheets/sheet1.xml": sheet}.items():
			part = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
			part.compress_type = zipfile.ZIP_DEFLATED
			archive.writestr(part, body.encode("utf-8"))
	return out.getvalue()
