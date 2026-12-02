"""Invoice export: identifiers stay text, amounts stay numbers (AJA-1760, AJA-1731).

The expected values come from the task and from contracts/tax-result.md, not from the code.
The invoice below is the frozen copy (`invoice`) of the worked example in AJA-1731:
net 135.00, tax 18.00, gross 153.00. All rates here are fictional.

Standard library only. Run from the repository root:

python3 -I -m unittest discover -s apps/platform_core/platform_core/tests -t apps/platform_core -p test_invoice_export.py -v
"""

from __future__ import annotations

import csv
import inspect
import io
import unittest
import zipfile
from decimal import Decimal
from xml.etree import ElementTree

from platform_core.invoice_export import COLUMNS, to_csv, to_xlsx

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def money(amount):
	return {"value": amount, "currency": "EUR"}


def line(line_id, description, net, rate, tax, gross, reason):
	return {
		"line_id": line_id,
		"description": description,
		"net": money(net),
		"tax_rate": rate,
		"tax": money(tax),
		"gross": money(gross),
		"tax_status": "calculated",
		"reason_code": reason,
		"label_key_short": "tax.status.calculated.short",
		"label_key_long": "tax.status.calculated.long",
	}


def invoice(**changes):
	snapshot = {
		"invoice_number": "00123",
		"issued_on": "2026-11-27",
		"currency": "EUR",
		"lines": [
			line("007", "Plan A", "90.00", "10", "9.00", "99.00", "TAX_REDUCED_RATE"),
			line("B", "Plan B", "45.00", "20", "9.00", "54.00", "TAX_STANDARD_RATE"),
		],
		"totals": {"net": money("135.00"), "tax": money("18.00"), "gross": money("153.00")},
	}
	snapshot.update(changes)
	return snapshot


def read_part(workbook, name):
	"""Parse one XML part of the workbook that the code under test has just written."""
	with zipfile.ZipFile(io.BytesIO(workbook)) as archive:
		return ElementTree.fromstring(archive.read(name))


def sheet_rows(workbook):
	"""Read the first sheet back as rows of {column name: (cell type, value)}."""
	root = read_part(workbook, "xl/worksheets/sheet1.xml")
	rows = []
	for row in root.iterfind("m:sheetData/m:row", NS):
		cells = {}
		for cell in row.iterfind("m:c", NS):
			letters = cell.get("r").rstrip("0123456789")
			index = 0
			for letter in letters:
				index = index * 26 + ord(letter) - ord("A") + 1
			kind = cell.get("t", "n")
			if kind == "inlineStr":
				cells[COLUMNS[index - 1]] = ("text", cell.find("m:is/m:t", NS).text or "")
			else:
				cells[COLUMNS[index - 1]] = ("number" if kind == "n" else kind, cell.find("m:v", NS).text)
		rows.append(cells)
	return rows


def csv_rows(text, delimiter):
	rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
	return [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]


class InvoiceExportTest(unittest.TestCase):
	# Test 1 of the task: an identifier with a leading zero leaves as text.
	def test_identifier_with_leading_zero_stays_text(self):
		rows = sheet_rows(to_xlsx(invoice()))
		self.assertEqual(rows[1]["invoice_number"], ("text", "00123"))
		self.assertEqual(rows[1]["line_id"], ("text", "007"))
		# The totals row carries the same invoice number.
		self.assertEqual(rows[-1]["invoice_number"], ("text", "00123"))

		for delimiter, file_format in ((",", "csv"), (";", "csv_semicolon")):
			first = csv_rows(to_csv(invoice(), file_format=file_format), delimiter)[0]
			self.assertEqual(first["invoice_number"], "00123")
			self.assertEqual(first["line_id"], "007")

	# Test 2 of the task: an amount leaves as a number, the currency has its own column.
	def test_amount_is_a_number_and_currency_is_its_own_column(self):
		rows = sheet_rows(to_xlsx(invoice()))
		header = [rows[0][name] for name in COLUMNS]
		self.assertEqual(header, [("text", name) for name in COLUMNS])
		self.assertIn("currency", COLUMNS)

		first = rows[1]
		for name, expected in (("net", "90.00"), ("tax", "9.00"), ("gross", "99.00")):
			kind, raw = first[name]
			self.assertEqual(kind, "number", name)
			self.assertEqual(Decimal(raw), Decimal(expected), name)
			self.assertNotIn("EUR", raw)
		self.assertEqual(first["currency"], ("text", "EUR"))
		self.assertEqual(first["tax_rate"][0], "number")
		self.assertEqual(Decimal(first["tax_rate"][1]), Decimal("10"))

	# Acceptance 2: the amounts in the file are the amounts of the document.
	def test_file_totals_equal_the_document_totals(self):
		document = invoice()
		rows = sheet_rows(to_xlsx(document))
		self.assertEqual([row["row_type"][1] for row in rows[1:]], ["line", "line", "total"])
		total = rows[-1]
		for name in ("net", "tax", "gross"):
			self.assertEqual(total[name][0], "number")
			self.assertEqual(Decimal(total[name][1]), Decimal(document["totals"][name]["value"]))
			lines_sum = sum((Decimal(row[name][1]) for row in rows[1:-1]), Decimal(0))
			self.assertEqual(lines_sum, Decimal(document["totals"][name]["value"]))
		self.assertEqual(total["currency"], ("text", "EUR"))

		last = csv_rows(to_csv(document), ",")[-1]
		self.assertEqual((last["net"], last["tax"], last["gross"]), ("135.00", "18.00", "153.00"))
		self.assertEqual(last["currency"], "EUR")

	def test_amount_keeps_two_decimals_in_the_sheet(self):
		workbook = to_xlsx(invoice())
		sheet = read_part(workbook, "xl/worksheets/sheet1.xml")
		styles = read_part(workbook, "xl/styles.xml")
		net_cell = sheet.find("m:sheetData/m:row[2]/m:c[@r='I2']", NS)
		self.assertEqual(COLUMNS[8], "net")
		style = styles.findall("m:cellXfs/m:xf", NS)[int(net_cell.get("s"))]
		# Built-in number format 2 is "0.00".
		self.assertEqual(style.get("numFmtId"), "2")

	# The file format picks the decimal separator. The language is not an input at all.
	def test_file_format_picks_the_decimal_separator(self):
		dot = csv_rows(to_csv(invoice(), file_format="csv"), ",")[0]
		comma = csv_rows(to_csv(invoice(), file_format="csv_semicolon"), ";")[0]
		self.assertEqual((dot["net"], dot["tax_rate"]), ("90.00", "10"))
		self.assertEqual((comma["net"], comma["gross"]), ("90,00", "99,00"))
		self.assertEqual(comma["currency"], "EUR")
		for export in (to_csv, to_xlsx):
			names = set(inspect.signature(export).parameters)
			self.assertFalse(names & {"language", "lang", "locale"}, export.__name__)
		with self.assertRaises(ValueError):
			to_csv(invoice(), file_format="tsv")

	def test_unknown_tax_is_refused_not_written_as_zero(self):
		document = invoice()
		document["lines"][0].update(tax=None, gross=None, tax_rate=None)
		for export in (to_csv, to_xlsx):
			with self.assertRaises(ValueError):
				export(document)

	# An unknown tax status is refused even when the line carries a "0.00" tax amount.
	def test_unknown_tax_status_is_refused_even_with_a_zero_amount(self):
		for status, reason in (
			("not_calculated", "TAX_MISSING_BILLING_COUNTRY"),
			("service_unavailable", "TAX_SERVICE_UNAVAILABLE"),
		):
			document = invoice()
			document["lines"][0].update(
				tax_status=status, reason_code=reason, tax_rate=None, tax=money("0.00"), gross=money("90.00")
			)
			for export in (to_csv, to_xlsx):
				with self.subTest(status=status, export=export.__name__), self.assertRaises(ValueError):
					export(document)

	def test_float_amount_and_mixed_currency_are_refused(self):
		as_float = invoice()
		as_float["lines"][0]["net"] = {"value": 90.0, "currency": "EUR"}
		mixed = invoice()
		mixed["lines"][1]["tax"] = {"value": "9.00", "currency": "USD"}
		for document in (as_float, mixed):
			for export in (to_csv, to_xlsx):
				with self.assertRaises(ValueError):
					export(document)

	def test_text_cannot_run_as_a_formula(self):
		document = invoice()
		document["lines"][0]["description"] = "=1+1"
		# In the sheet the text is an inline string cell, so it is never a formula.
		self.assertEqual(sheet_rows(to_xlsx(document))[1]["description"], ("text", "=1+1"))
		# CSV has no cell types, so the text gets a leading apostrophe.
		self.assertEqual(csv_rows(to_csv(document), ",")[0]["description"], "'=1+1")

	def test_markup_characters_in_text_survive_the_sheet(self):
		document = invoice()
		document["lines"][0]["description"] = 'A & B <c> "d"'
		self.assertEqual(sheet_rows(to_xlsx(document))[1]["description"], ("text", 'A & B <c> "d"'))

	def test_same_invoice_gives_the_same_bytes(self):
		self.assertEqual(to_xlsx(invoice()), to_xlsx(invoice()))


if __name__ == "__main__":
	unittest.main()
