"""Invoice export: identifiers leave as text, amounts leave as numbers (AJA-1760, CC-40).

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

`CsvTableWriter` is the one CSV writer of the product. The list export of the panel uses it too,
with the delimiter, decimal separator and byte order mark of the user's region (CC-P276).

Company invoice downloads (`InvoiceDownloadService`, CC-40) build on the same CSV and spreadsheet
writers while verifying the site's company, the caller's download permission, and the invoice
record's owner before any document is built.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from typing import Any, Protocol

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
COMPANY_INVOICE_COLUMNS = (
	"row_type",
	"company",
	"billing_period",
	*COLUMNS[1:],
)
AMOUNT_COLUMNS = ("net", "tax", "gross")

# file format -> (column delimiter, decimal separator)
CSV_FORMATS = {"csv": (",", "."), "csv_semicolon": (";", ",")}
CSV_DELIMITERS = (",", ";", "\t")
DECIMAL_SEPARATORS = (".", ",")
UTF8_BOM = b"\xef\xbb\xbf"
EXPORT_FORMATS = ("csv", "csv_semicolon", "xlsx")
XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_CONTENT_TYPE = "text/csv; charset=utf-8"
DENIED_MESSAGE = "You do not have permission to download this invoice."

_AMOUNT = re.compile(r"-?\d+\.\d{2}")
_RATE = re.compile(r"\d+(\.\d{1,4})?")
# With these statuses the tax is unknown, whatever amount the line carries.
_UNKNOWN_TAX_STATUSES = ("not_calculated", "service_unavailable")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# XML 1.0 allows no control character except tab, line feed and carriage return.
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_MAX_INVOICE_NUMBER_LENGTH = 140
_SAFE_STEM = re.compile(r"[^A-Za-z0-9_.-]+")


class InvoiceAccessDeniedError(PermissionError):
	"""The caller is not authorized to download the requested company invoice."""


@dataclass(frozen=True, slots=True)
class DownloadedInvoice:
	"""Rendered invoice attachment ready to be sent to an authorized company."""

	filename: str
	content_type: str
	content: bytes


class InvoiceSiteContext(Protocol):
	"""Server-side site context supplying the authenticated caller and site company."""

	def current_user(self) -> str: ...

	def current_company(self) -> str: ...

	def current_site(self) -> str: ...


class InvoiceDownloadAuthorizer(Protocol):
	"""Server-side permission checks across company, user, and invoice record."""

	def may_download(self, user: str, company: str) -> bool: ...

	def may_read_record(
		self,
		user: str,
		company: str,
		site: str,
		invoice_record: Mapping[str, Any],
	) -> bool: ...


class InvoiceRepository(Protocol):
	"""Read-only source of issued company invoice records."""

	def find_invoice(self, invoice_number: str) -> Mapping[str, Any] | None: ...


class InMemoryInvoiceRepository:
	"""Stores frozen copies of issued company invoices for isolated tests and local composition."""

	def __init__(self, invoices: Sequence[Mapping[str, Any]] = ()) -> None:
		self._records: dict[str, str] = {}
		for entry in invoices:
			number = _required_text(entry.get("invoice_number"), "invoice_number")
			self._records[number] = json.dumps(dict(entry), sort_keys=True, ensure_ascii=False)

	def find_invoice(self, invoice_number: str) -> dict[str, Any] | None:
		stored = self._records.get(invoice_number)
		if stored is None:
			return None
		return json.loads(stored)


def _required_text(raw: Any, where: str) -> str:
	if not isinstance(raw, str) or not raw.strip():
		raise ValueError(f"{where}: non-empty text is required")
	return raw.strip()


def _billing_period(invoice_record: Mapping[str, Any]) -> str:
	explicit = invoice_record.get("billing_period")
	if isinstance(explicit, str) and explicit.strip():
		return explicit.strip()
	period_start = invoice_record.get("period_start")
	period_end = invoice_record.get("period_end")
	if (
		isinstance(period_start, str)
		and period_start.strip()
		and isinstance(period_end, str)
		and period_end.strip()
	):
		return f"{period_start.strip()}..{period_end.strip()}"
	raise ValueError("billing_period: non-empty billing period is required")


def _company_identifier(invoice_record: Mapping[str, Any]) -> str:
	owner = invoice_record.get("company")
	if not isinstance(owner, str) or not owner.strip():
		owner = invoice_record.get("organization")
	return _required_text(owner, "company")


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


def _company_rows(invoice_record: Mapping[str, Any]) -> list[dict[str, str | Decimal | None]]:
	company = _company_identifier(invoice_record)
	billing_period = _billing_period(invoice_record)
	return [{**row, "company": company, "billing_period": billing_period} for row in _rows(invoice_record)]


def _plain(number: Decimal) -> str:
	return format(number, "f")


@dataclass(frozen=True, slots=True)
class CsvLayout:
	"""How a CSV file is written: column delimiter, decimal mark, byte order mark and quoting.

	With `quote_text` every text cell is quoted and every number cell stays bare, so a reader
	can tell "00123" the text from 123 the number.
	"""

	delimiter: str = ","
	decimal_separator: str = "."
	bom: bool = False
	quote_text: bool = False

	def __post_init__(self) -> None:
		if self.delimiter not in CSV_DELIMITERS:
			raise ValueError(f"unknown delimiter: {self.delimiter!r}")
		if self.decimal_separator not in DECIMAL_SEPARATORS:
			raise ValueError(f"unknown decimal separator: {self.decimal_separator!r}")
		if self.delimiter == self.decimal_separator:
			raise ValueError("the delimiter must differ from the decimal separator")


class _Bare:
	"""Number text that the writer leaves unquoted. The csv module quotes only `str` cells."""

	__slots__ = ("text",)

	def __init__(self, text: str) -> None:
		self.text = text

	def __str__(self) -> str:
		return self.text


class CsvTableWriter:
	"""Write rows of cells as CSV text or bytes (CC-40, CC-194, CC-P276).

	A cell is None, text or a number. A number is written in plain digits with the layout's
	decimal mark, never in exponent form. A float is written by its shortest exact text.
	Text that starts like a formula gets a leading apostrophe, so a spreadsheet does not run it.
	"""

	def __init__(self, layout: CsvLayout | None = None) -> None:
		self._layout = CsvLayout() if layout is None else layout

	@property
	def layout(self) -> CsvLayout:
		return self._layout

	def number_text(self, number: int | float | Decimal) -> str:
		if isinstance(number, bool):
			return "1" if number else "0"
		if isinstance(number, int):
			return str(number)
		exact = Decimal(repr(number)) if isinstance(number, float) else number
		if not exact.is_finite():
			return str(number)
		return _plain(exact).replace(".", self._layout.decimal_separator)

	def cell(self, cell_value: Any) -> Any:
		if cell_value is None:
			return ""
		if isinstance(cell_value, (bool, int, float, Decimal)):
			text = self.number_text(cell_value)
			return _Bare(text) if self._layout.quote_text else text
		text = cell_value if isinstance(cell_value, str) else str(cell_value)
		# CSV has no cell types. The apostrophe stops a spreadsheet from running the text.
		return "'" + text if text.startswith(_FORMULA_START) else text

	def text(self, rows: Iterable[Sequence[Any]]) -> str:
		out = io.StringIO()
		writer = csv.writer(
			out,
			delimiter=self._layout.delimiter,
			lineterminator="\r\n",
			quoting=csv.QUOTE_STRINGS if self._layout.quote_text else csv.QUOTE_MINIMAL,
		)
		for row in rows:
			writer.writerow([self.cell(cell_value) for cell_value in row])
		return out.getvalue()

	def encode(self, rows: Iterable[Sequence[Any]]) -> bytes:
		body = self.text(rows).encode("utf-8")
		return UTF8_BOM + body if self._layout.bom else body


def _write_csv(
	rows: Sequence[Mapping[str, str | Decimal | None]],
	columns: Sequence[str],
	*,
	file_format: str = "csv",
) -> str:
	if file_format not in CSV_FORMATS:
		raise ValueError(f"unknown file format: {file_format!r}")
	delimiter, decimal_separator = CSV_FORMATS[file_format]
	writer = CsvTableWriter(CsvLayout(delimiter=delimiter, decimal_separator=decimal_separator))
	return writer.text([columns, *([row.get(name) for name in columns] for row in rows)])


def rows_to_csv(
	rows: Sequence[Mapping[str, str | Decimal | None]],
	columns: Sequence[str],
	*,
	file_format: str = "csv",
) -> str:
	"""Return any table as CSV text with the same cell rules as an invoice (CC-P228).

	Text that a spreadsheet would run as a formula gets a leading apostrophe. Other exports, such
	as the audit record export, use this writer so the rule lives in one place.
	"""
	return _write_csv(rows, columns, file_format=file_format)


def to_csv(invoice: Mapping[str, Any], *, file_format: str = "csv") -> str:
	"""Return the invoice as CSV text. `file_format` picks the delimiter and the decimal separator."""
	return _write_csv(_rows(invoice), COLUMNS, file_format=file_format)


def company_invoice_to_csv(invoice_record: Mapping[str, Any], *, file_format: str = "csv") -> str:
	"""Return a company invoice record as CSV text carrying company, period, lines, and totals."""
	return _write_csv(_company_rows(invoice_record), COMPANY_INVOICE_COLUMNS, file_format=file_format)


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


def _write_xlsx(
	rows: Sequence[Mapping[str, str | Decimal | None]],
	columns: Sequence[str],
) -> bytes:
	table: list[Mapping[str, str | Decimal | None]] = [{name: name for name in columns}, *rows]
	sheet_rows = []
	for number, row in enumerate(table, start=1):
		cells = "".join(
			_sheet_cell(f"{_column_letters(index)}{number}", name, row.get(name))
			for index, name in enumerate(columns, start=1)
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


def to_xlsx(invoice: Mapping[str, Any]) -> bytes:
	"""Return the invoice as a spreadsheet file. The same invoice gives the same bytes."""
	return _write_xlsx(_rows(invoice), COLUMNS)


def company_invoice_to_xlsx(invoice_record: Mapping[str, Any]) -> bytes:
	"""Return a company invoice record as a spreadsheet carrying company, period, lines, and totals."""
	return _write_xlsx(_company_rows(invoice_record), COMPANY_INVOICE_COLUMNS)


def _clean_invoice_number(invoice_number: str) -> str:
	if not isinstance(invoice_number, str):
		raise ValueError("invoice_number must be text")
	cleaned = invoice_number.strip()
	if (
		not cleaned
		or len(cleaned) > _MAX_INVOICE_NUMBER_LENGTH
		or any(ord(character) < 32 or ord(character) == 127 for character in cleaned)
	):
		raise ValueError("invoice_number is invalid")
	return cleaned


class InvoiceDownloadService:
	"""Verifies company, caller permission, and invoice ownership before building an export file."""

	def __init__(
		self,
		*,
		site_context: InvoiceSiteContext,
		authorizer: InvoiceDownloadAuthorizer,
		repository: InvoiceRepository,
	) -> None:
		self._site_context = site_context
		self._authorizer = authorizer
		self._repository = repository

	def check_permission(self) -> tuple[str, str, str]:
		"""Verify the signed-in caller and company download right on the current site."""
		caller = self._site_context.current_user()
		company = self._site_context.current_company()
		site = self._site_context.current_site()
		if self._authorizer.may_download(caller, company) is not True:
			raise InvoiceAccessDeniedError(DENIED_MESSAGE)
		return caller, company, site

	def download(self, invoice_number: str, *, file_format: str = "csv") -> DownloadedInvoice:
		"""Verify ownership of `invoice_number` and render the document for the authorized company."""
		caller, company, site = self.check_permission()
		cleaned_number = _clean_invoice_number(invoice_number)
		if file_format not in EXPORT_FORMATS:
			raise ValueError(f"unknown file format: {file_format!r}")

		invoice_record = self._repository.find_invoice(cleaned_number)
		if (
			invoice_record is None
			or self._authorizer.may_read_record(caller, company, site, invoice_record) is not True
		):
			raise InvoiceAccessDeniedError(DENIED_MESSAGE)

		safe_stem = _SAFE_STEM.sub("-", cleaned_number).strip("-.") or "export"
		if file_format == "xlsx":
			return DownloadedInvoice(
				filename=f"invoice-{safe_stem}.xlsx",
				content_type=XLSX_CONTENT_TYPE,
				content=company_invoice_to_xlsx(invoice_record),
			)
		return DownloadedInvoice(
			filename=f"invoice-{safe_stem}.csv",
			content_type=CSV_CONTENT_TYPE,
			content=company_invoice_to_csv(invoice_record, file_format=file_format).encode("utf-8"),
		)
