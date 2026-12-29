# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
"""CC-P376: a plain-language question goes to the right report, and the server computes the number.

The tests run `platform_core.ai.report_question.ReportQuestionRouter`, the router that the
conductor endpoint `platform_core.api.ai.ask_conductor` calls through `report_question.ask`.
Three reports with known numbers, a fake model and a fake report source stand in for the Frappe
site and the model gateway. No request goes to a model provider. The module has no Frappe import
at load time, so the file runs without a bench:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p376.py -v
"""

import ast
import datetime
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import report_question as rq

TODAY = datetime.date(2026, 12, 29)
SALES = "Sales Summary"
PURCHASES = "Purchase Summary"
STOCK = "Stock Balance"

# Rows of the three reports with known numbers. Each row carries its posting date, so the fake
# source keeps only the rows of the period the server asked for.
REPORT_ROWS = {
	SALES: [
		{"posting_date": "2026-11-03", "customer_group": "Retail", "grand_total": 1200.50},
		{"posting_date": "2026-11-17", "customer_group": "Wholesale", "grand_total": 3400},
		{"posting_date": "2026-11-30", "customer_group": "Retail", "grand_total": "899.25"},
		{"posting_date": "2026-12-02", "customer_group": "Retail", "grand_total": 5000},
		{"posting_date": "2026-10-31", "customer_group": "Retail", "grand_total": 7000},
	],
	PURCHASES: [
		{"posting_date": "2026-11-10", "supplier_group": "Raw", "grand_total": 410},
		{"posting_date": "2026-11-20", "supplier_group": "Raw", "grand_total": 90},
	],
	STOCK: [
		{"posting_date": "2026-11-10", "warehouse": "Main", "qty": 40},
	],
}
COLUMNS = {
	SALES: [
		{"fieldname": "posting_date", "label": "Date", "fieldtype": "Date"},
		{"fieldname": "customer_group", "label": "Customer Group", "fieldtype": "Data"},
		{"fieldname": "grand_total", "label": "Sales Amount", "fieldtype": "Currency"},
	],
	PURCHASES: [
		{"fieldname": "posting_date", "label": "Date", "fieldtype": "Date"},
		{"fieldname": "supplier_group", "label": "Supplier Group", "fieldtype": "Data"},
		{"fieldname": "grand_total", "label": "Purchase Amount", "fieldtype": "Currency"},
	],
	STOCK: [
		{"fieldname": "posting_date", "label": "Date", "fieldtype": "Date"},
		{"fieldname": "warehouse", "label": "Warehouse", "fieldtype": "Data"},
		{"fieldname": "qty", "label": "Quantity", "fieldtype": "Float"},
	],
}
CATALOG = [
	rq.parse_declaration(
		{
			"report": SALES,
			"description": "Total sales amount of submitted sales invoices.",
			"value_field": "grand_total",
			"filters": ["customer_group"],
		}
	),
	rq.parse_declaration(
		{
			"report": PURCHASES,
			"description": "Total purchase amount of submitted purchase invoices.",
			"value_field": "grand_total",
			"filters": ["supplier_group"],
		}
	),
	rq.parse_declaration(
		{"report": STOCK, "description": "Quantity in stock per warehouse.", "value_field": "qty"}
	),
]
TR = {
	rq.ANSWER_TEXT: "{0}: {1}. Kaynak rapor: {2}. Dönem: {3} - {4}. Süzgeçler: {5}.",
	rq.NO_FILTERS_TEXT: "yok",
	rq.MISSING_TEXT: "Bu soruyu yanıtlayan ve çalıştırabileceğiniz bir rapor yok. Sayı verilmedi.",
}


def translate(message, language):
	return TR[message] if language == "tr" else message


def turkish_number(total):
	"""Turkish number format: dot for thousands, comma for decimals."""
	whole, _dot, fraction = f"{total:,.2f}".partition(".")
	return f"{whole.replace(',', '.')},{fraction}"


class FakeModel:
	"""Stands in for the conductor's model behind the gateway. It returns a fixed choice."""

	def __init__(self, choice):
		self.choice = choice
		self.calls = []

	def complete_json(self, messages, schema, limit):
		self.calls.append((messages, schema, limit))
		if isinstance(self.choice, Exception):
			raise self.choice
		return dict(self.choice)


class FakeSource:
	"""Stands in for the panel report path. `allowed` lists the reports the user may run."""

	def __init__(self, allowed=(SALES, PURCHASES, STOCK), refuse_run=False):
		self.allowed = set(allowed)
		self.refuse_run = refuse_run
		self.runs = []

	def may_run(self, entry):
		return entry.report in self.allowed

	def run(self, entry, filters):
		self.runs.append((entry.report, dict(filters)))
		if self.refuse_run or entry.report not in self.allowed:
			raise rq.ReportRefusedError(entry.report)
		start, end = filters[entry.from_filter], filters[entry.to_filter]
		rows = [
			row
			for row in REPORT_ROWS[entry.report]
			if start <= row["posting_date"] <= end
			and all(row.get(name) == wanted for name, wanted in filters.items() if name in entry.filters)
		]
		return COLUMNS[entry.report], rows


def router(model, source):
	return rq.ReportQuestionRouter(
		model=model,
		catalog=CATALOG,
		source=source,
		today=lambda: TODAY,
		translate=translate,
		format_number=turkish_number,
	)


class ReportAnswerTest(unittest.TestCase):
	"""CC-P376-A: the user asks how much was sold last month, in Turkish.

	The figure equals the figure of the source report.
	"""

	def test_last_month_sales_equals_source_report(self):
		model = FakeModel({"kind": "report", "language": "tr", "report": SALES, "period": "last_month"})
		source = FakeSource()

		routed = router(model, source).route("Geçen ay ne kadar sattık?")

		# The source report's own rows for November 2026, added up independently of the router.
		november = [row for row in REPORT_ROWS[SALES] if row["posting_date"].startswith("2026-11")]
		expected = sum(Decimal(str(row["grand_total"])) for row in november)
		self.assertEqual(Decimal("5499.75"), expected)
		report = routed["report"]
		self.assertEqual("answered", report["status"])
		self.assertEqual(SALES, report["name"])
		self.assertEqual(expected, Decimal(report["value"]))
		self.assertEqual(
			{"key": "last_month", "from_date": "2026-11-01", "to_date": "2026-11-30"}, report["period"]
		)
		self.assertEqual({}, report["filters"])
		self.assertEqual("tr", routed["language"])
		self.assertEqual(
			"Sales Amount: 5.499,75. Kaynak rapor: Sales Summary. Dönem: 2026-11-01 - 2026-11-30. Süzgeçler: yok.",
			routed["answer"],
		)
		# The server set the period. The model chose only the report and the period key.
		self.assertEqual([(SALES, {"from_date": "2026-11-01", "to_date": "2026-11-30"})], source.runs)

	def test_filters_chosen_by_the_model_reach_the_report_and_the_answer(self):
		model = FakeModel(
			{
				"kind": "report",
				"language": "tr",
				"report": SALES,
				"period": "last_month",
				"filters": {"customer_group": "Retail"},
			}
		)
		source = FakeSource()

		routed = router(model, source).route("Geçen ay perakendede ne kadar sattık?")

		self.assertEqual("2099.75", routed["report"]["value"])
		self.assertEqual({"customer_group": "Retail"}, routed["report"]["filters"])
		self.assertIn("Süzgeçler: customer_group = Retail.", routed["answer"])
		self.assertEqual("Retail", source.runs[0][1]["customer_group"])

	def test_model_sees_reports_and_a_schema_without_query_text(self):
		model = FakeModel({"kind": "report", "language": "tr", "report": SALES, "period": "last_month"})

		router(model, FakeSource()).route("Geçen ay ne kadar sattık?")

		messages, schema, _limit = model.calls[0]
		self.assertEqual({"kind", "language", "report", "period", "filters"}, set(schema["properties"]))
		self.assertFalse(schema["additionalProperties"])
		self.assertEqual([SALES, PURCHASES, STOCK, None], schema["properties"]["report"]["enum"])
		self.assertIn("Never write a number, a query or SQL.", messages[0]["content"])
		self.assertEqual("Geçen ay ne kadar sattık?", messages[-1]["content"])

	def test_a_number_or_query_text_from_the_model_is_refused(self):
		for extra in ({"value": "999999"}, {"sql": "SELECT SUM(grand_total) FROM tabSales"}):
			with self.subTest(extra=extra):
				model = FakeModel(
					{"kind": "report", "language": "tr", "report": SALES, "period": "last_month", **extra}
				)
				source = FakeSource()

				routed = router(model, source).route("Geçen ay ne kadar sattık?")

				self.assertEqual({"status": "no_report"}, routed["report"])
				self.assertEqual([], source.runs)
				self.assertNotIn("999999", routed["answer"])

	def test_an_undeclared_filter_is_refused(self):
		model = FakeModel(
			{
				"kind": "report",
				"language": "tr",
				"report": SALES,
				"period": "last_month",
				"filters": {"company": "Other Company"},
			}
		)
		source = FakeSource()

		routed = router(model, source).route("Geçen ay ne kadar sattık?")

		self.assertEqual({"status": "no_report"}, routed["report"])
		self.assertEqual([], source.runs)

	def test_a_question_without_a_figure_goes_to_the_conductor(self):
		model = FakeModel({"kind": "other", "language": "tr"})

		self.assertIsNone(router(model, FakeSource()).route("Merhaba, nasılsın?"))

	def test_without_the_model_the_conductor_answers(self):
		model = FakeModel(RuntimeError("no_route"))

		self.assertIsNone(router(model, FakeSource()).route("Geçen ay ne kadar sattık?"))


class NoReportTest(unittest.TestCase):
	"""CC-P376-B: no report fits the question. The answer says so and gives no number."""

	def assert_no_figure(self, routed):
		self.assertEqual({"status": "no_report"}, routed["report"])
		self.assertEqual(TR[rq.MISSING_TEXT], routed["answer"])
		self.assertFalse(any(character.isdigit() for character in routed["answer"]))
		for name in (SALES, PURCHASES, STOCK):
			self.assertNotIn(name, routed["answer"])

	def test_model_finds_no_report(self):
		model = FakeModel({"kind": "no_report", "language": "tr"})
		source = FakeSource()

		routed = router(model, source).route("Geçen ay kaç yeni çalışan aldık?")

		self.assert_no_figure(routed)
		self.assertEqual([], source.runs)

	def test_unknown_report_name_from_the_model(self):
		model = FakeModel(
			{"kind": "report", "language": "tr", "report": "Hiring Summary", "period": "last_month"}
		)
		source = FakeSource()

		routed = router(model, source).route("Geçen ay kaç yeni çalışan aldık?")

		self.assert_no_figure(routed)
		self.assertEqual([], source.runs)

	def test_report_without_the_value_column_gives_no_number(self):
		broken = rq.parse_declaration(
			{"report": STOCK, "description": "Stock value.", "value_field": "stock_value"}
		)
		model = FakeModel({"kind": "report", "language": "tr", "report": STOCK, "period": "this_month"})
		routed = rq.ReportQuestionRouter(model, [broken], FakeSource(), lambda: TODAY, translate).route(
			"Bu ay stok değeri ne?"
		)

		self.assert_no_figure(routed)


class NoReportRightTest(unittest.TestCase):
	"""CC-P376-C: the user has no report right. No number and no report name appear."""

	def test_no_report_name_reaches_the_model_or_the_answer(self):
		# A model that still names a report it was not offered.
		model = FakeModel({"kind": "report", "language": "tr", "report": SALES, "period": "last_month"})
		source = FakeSource(allowed=())

		routed = router(model, source).route("Geçen ay ne kadar sattık?")

		messages, schema, _limit = model.calls[0]
		for name in (SALES, PURCHASES, STOCK):
			self.assertNotIn(name, messages[0]["content"])
		self.assertEqual({"type": "null"}, schema["properties"]["report"])
		self.assertEqual([], source.runs)
		self.assertEqual({"status": "no_report"}, routed["report"])
		self.assertEqual(TR[rq.MISSING_TEXT], routed["answer"])
		self.assertFalse(any(character.isdigit() for character in routed["answer"]))
		self.assertNotIn(SALES, json.dumps(routed, ensure_ascii=False))

	def test_right_lost_before_the_run_gives_no_number(self):
		model = FakeModel({"kind": "report", "language": "tr", "report": SALES, "period": "last_month"})

		routed = router(model, FakeSource(refuse_run=True)).route("Geçen ay ne kadar sattık?")

		self.assertEqual({"status": "no_report"}, routed["report"])
		self.assertNotIn(SALES, json.dumps(routed, ensure_ascii=False))
		self.assertFalse(any(character.isdigit() for character in routed["answer"]))


class DeclarationAndPeriodTest(unittest.TestCase):
	def test_periods(self):
		self.assertEqual(
			(datetime.date(2025, 12, 1), datetime.date(2025, 12, 31)),
			rq.period_range("last_month", datetime.date(2026, 1, 15)),
		)
		self.assertEqual(
			(datetime.date(2024, 2, 1), datetime.date(2024, 2, 29)),
			rq.period_range("this_month", datetime.date(2024, 2, 10)),
		)
		self.assertEqual(
			(datetime.date(2025, 1, 1), datetime.date(2025, 12, 31)),
			rq.period_range("last_year", TODAY),
		)

	def test_invalid_declarations(self):
		for raw in (
			{"report": SALES, "description": "x"},
			{"report": SALES, "description": "x", "value_field": "grand_total", "filters": ["from_date"]},
			{"report": SALES, "description": "", "value_field": "grand_total"},
			{"report": SALES, "description": "x", "value_field": "SUM(x)"},
		):
			with self.subTest(raw=raw), self.assertRaises(rq.InvalidDeclarationError):
				rq.parse_declaration(raw)

	def test_non_numeric_cell_gives_no_total(self):
		with self.assertRaises(rq.ReportRefusedError):
			rq.column_total(COLUMNS[SALES], [{"grand_total": "many"}], "grand_total")


class EndpointWiringTest(unittest.TestCase):
	"""The conductor endpoint sends every message through the report router first."""

	def test_ask_conductor_calls_report_question(self):
		source = (APP / "platform_core" / "api" / "ai.py").read_text(encoding="utf-8")
		function = next(
			node
			for node in ast.walk(ast.parse(source))
			if isinstance(node, ast.FunctionDef) and node.name == "ask_conductor"
		)
		calls = {ast.unparse(node.func) for node in ast.walk(function) if isinstance(node, ast.Call)}
		self.assertIn("report_question.ask", calls)


if __name__ == "__main__":
	unittest.main()
