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
import types
import unittest
from contextlib import ExitStack, contextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import report_question as rq
from platform_core.ai.conductor_budget import InvalidLimitsError, RequestBudget, RequestLimits

TODAY = datetime.date(2026, 12, 29)
SALES = "Sales Summary"
PURCHASES = "Purchase Summary"
STOCK = "Stock Balance"

# Rows of the three reports with known numbers. Each row carries its posting date, so the fake
# source keeps only the rows of the period the server asked for.
REPORT_ROWS = {
	SALES: [
		{"posting_date": "2026-11-03", "customer_group": "Retail", "grand_total": 1200.50, "currency": "TRY"},
		{"posting_date": "2026-11-17", "customer_group": "Wholesale", "grand_total": 3400, "currency": "TRY"},
		{
			"posting_date": "2026-11-30",
			"customer_group": "Retail",
			"grand_total": "899.25",
			"currency": "TRY",
		},
		{"posting_date": "2026-12-02", "customer_group": "Retail", "grand_total": 5000, "currency": "TRY"},
		{"posting_date": "2026-10-31", "customer_group": "Retail", "grand_total": 7000, "currency": "TRY"},
	],
	PURCHASES: [
		{"posting_date": "2026-11-10", "supplier_group": "Raw", "grand_total": 410, "currency": "TRY"},
		{"posting_date": "2026-11-20", "supplier_group": "Raw", "grand_total": 90, "currency": "TRY"},
	],
	STOCK: [
		{"posting_date": "2026-11-10", "warehouse": "Main", "qty": 40},
	],
}
COLUMNS = {
	SALES: [
		{"fieldname": "posting_date", "label": "Date", "fieldtype": "Date"},
		{"fieldname": "customer_group", "label": "Customer Group", "fieldtype": "Data"},
		{"fieldname": "currency", "label": "Currency", "fieldtype": "Link", "options": "Currency"},
		{"fieldname": "grand_total", "label": "Sales Amount", "fieldtype": "Currency", "options": "currency"},
	],
	PURCHASES: [
		{"fieldname": "posting_date", "label": "Date", "fieldtype": "Date"},
		{"fieldname": "supplier_group", "label": "Supplier Group", "fieldtype": "Data"},
		{"fieldname": "currency", "label": "Currency", "fieldtype": "Link", "options": "Currency"},
		{
			"fieldname": "grand_total",
			"label": "Purchase Amount",
			"fieldtype": "Currency",
			"options": "currency",
		},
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
	rq.ANSWER_TEXT: "{0}: {1}. Kaynak rapor: {2}. Dönem: {3} - {4}. Süzgeçler: {5}. Şirketler: {6}.",
	rq.ALL_COMPANIES_TEXT: "şirketle sınırlı değil",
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

	def __init__(self, allowed=(SALES, PURCHASES, STOCK), refuse_run=False, companies=("Demo TR",)):
		self.allowed = set(allowed)
		self.refuse_run = refuse_run
		self.companies = companies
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
		return COLUMNS[entry.report], rows, self.companies


def router(model, source, **options):
	return rq.ReportQuestionRouter(
		model=model,
		catalog=CATALOG,
		source=source,
		today=lambda: TODAY,
		translate=translate,
		format_number=turkish_number,
		**options,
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
		self.assertEqual("TRY", report["currency"])
		self.assertEqual(["Demo TR"], report["companies"])
		self.assertEqual("tr", routed["language"])
		self.assertEqual(
			"Sales Amount: 5.499,75 TRY. Kaynak rapor: Sales Summary. Dönem: 2026-11-01 - 2026-11-30. "
			"Süzgeçler: yok. Şirketler: Demo TR.",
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
		self.assertIn("Süzgeçler: customer_group = Retail. Şirketler: Demo TR.", routed["answer"])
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


LAST_MONTH_SALES = {"kind": "report", "language": "tr", "report": SALES, "period": "last_month"}
QUESTION = "Geçen ay ne kadar sattık?"
CURRENCY = {"fieldname": "currency", "label": "Currency", "fieldtype": "Link", "options": "Currency"}
AMOUNT = {"fieldname": "grand_total", "label": "Sales Amount", "fieldtype": "Currency", "options": "currency"}
TREE_ROWS = [
	{"account": "Sales", "indent": 0, "grand_total": 15, "currency": "TRY"},
	{"account": "Retail", "indent": 1, "parent_account": "Sales", "grand_total": 10, "currency": "TRY"},
	{"account": "Online", "indent": 1, "parent_account": "Sales", "grand_total": 5, "currency": "TRY"},
]


class TableSource(FakeSource):
	"""Returns the same columns and rows for every report."""

	def __init__(self, columns, rows, companies=("Demo TR",)):
		super().__init__(companies=companies)
		self.columns, self.rows = columns, rows

	def run(self, entry, filters):
		self.runs.append((entry.report, dict(filters)))
		return self.columns, self.rows, self.companies


class FigureRulesTest(unittest.TestCase):
	"""Currency, tree rows and company scope decide whether the server may give a figure."""

	def route(self, columns, rows, catalog=CATALOG, companies=("Demo TR",)):
		source = TableSource(columns, rows, companies)
		return rq.ReportQuestionRouter(
			FakeModel(LAST_MONTH_SALES), catalog, source, lambda: TODAY, translate
		).route(QUESTION)

	def test_currency_of_each_row_comes_from_the_options_column(self):
		rows = [{"currency": "USD", "grand_total": 10}, {"currency": "USD", "grand_total": 5}]
		routed = self.route([CURRENCY, AMOUNT], rows)
		self.assertEqual("USD", routed["report"]["currency"])
		self.assertIn("Sales Amount: 15 USD.", routed["answer"])

	def test_fixed_currency_in_the_options(self):
		routed = self.route([{**AMOUNT, "options": "EUR"}], [{"grand_total": 7}])
		self.assertEqual("EUR", routed["report"]["currency"])

	def test_mixed_or_unknown_currency_is_refused(self):
		for columns, rows in (
			(
				[CURRENCY, AMOUNT],
				[{"currency": "USD", "grand_total": 10}, {"currency": "TRY", "grand_total": 5}],
			),
			([CURRENCY, AMOUNT], [{"currency": "", "grand_total": 10}]),
			([{**AMOUNT, "options": None}], [{"grand_total": 10}]),
			([{**AMOUNT, "options": "Company:company:default_currency"}], [{"grand_total": 10}]),
		):
			with self.subTest(rows=rows, columns=columns):
				self.assertEqual({"status": "no_report"}, self.route(columns, rows)["report"])

	def test_tree_output_without_declared_leaf_rows_is_refused(self):
		self.assertEqual({"status": "no_report"}, self.route([CURRENCY, AMOUNT], TREE_ROWS)["report"])
		parent_only = [{key: row[key] for key in row if key != "indent"} for row in TREE_ROWS]
		self.assertEqual({"status": "no_report"}, self.route([CURRENCY, AMOUNT], parent_only)["report"])

	def test_declared_leaf_rows_of_a_tree_are_added_up_once(self):
		leaves = rq.parse_declaration(
			{"report": SALES, "description": "Sales tree.", "value_field": "grand_total", "leaf_rows": True}
		)
		routed = self.route([CURRENCY, AMOUNT], TREE_ROWS, catalog=[leaves])
		self.assertEqual("15", routed["report"]["value"])

	def test_empty_company_scope_is_refused_instead_of_zero(self):
		routed = self.route([CURRENCY, AMOUNT], [], companies=())
		self.assertEqual({"status": "no_report"}, routed["report"])
		self.assertFalse(any(character.isdigit() for character in routed["answer"]))

	def test_answer_names_the_companies_it_covers(self):
		rows = [{"currency": "TRY", "grand_total": 1}]
		routed = self.route([CURRENCY, AMOUNT], rows, companies=("Demo TR", "Demo Export"))
		self.assertEqual(["Demo TR", "Demo Export"], routed["report"]["companies"])
		self.assertTrue(routed["answer"].endswith("Şirketler: Demo TR, Demo Export."))
		unlimited = self.route([CURRENCY, AMOUNT], rows, companies=None)
		self.assertIsNone(unlimited["report"]["companies"])
		self.assertTrue(unlimited["answer"].endswith("Şirketler: şirketle sınırlı değil."))


class ConductorRulesTest(unittest.TestCase):
	"""The router keeps the conductor's limits, log and history rules."""

	def test_invalid_limits_stop_before_the_model(self):
		errors, model = [], FakeModel(LAST_MONTH_SALES)

		def broken_limits():
			raise InvalidLimitsError("max_steps")

		routed = router(model, FakeSource(), limits_reader=broken_limits, log_error=errors.append).route(
			QUESTION
		)

		self.assertIsNone(routed)
		self.assertEqual([], model.calls)
		self.assertEqual(["InvalidLimitsError"], [type(error).__name__ for error in errors])

	def test_answer_shares_the_budget_and_records_the_ai_step(self):
		steps = []
		built = router(
			FakeModel(LAST_MONTH_SALES),
			FakeSource(),
			limits_reader=lambda: RequestLimits(max_steps=3),
			record_step=lambda decision, started: steps.append(decision),
		)

		answer = rq.conductor_answer("conversation-1", built.route(QUESTION), built.budget)

		self.assertEqual(["allowed"], steps)
		self.assertEqual(3, answer["budget"]["limits"]["max_steps"])
		self.assertEqual(1, answer["budget"]["used"]["steps"])

	def test_remaining_limits_for_the_conductor(self):
		ticks = iter([100.0, 104.0])
		budget = RequestBudget(RequestLimits(max_seconds=60.0), clock=lambda: next(ticks))
		self.assertEqual(56.0, rq.remaining_limits(budget).max_seconds)

	def test_bounded_history_reaches_the_model(self):
		history = [{"role": ("user", "assistant")[turn % 2], "content": f"turn {turn}"} for turn in range(14)]
		model = FakeModel(LAST_MONTH_SALES)

		router(model, FakeSource()).route("Peki geçen ay?", history)

		messages = model.calls[0][0]
		self.assertEqual(
			[turn["content"] for turn in history[-10:]], [message["content"] for message in messages[1:-1]]
		)
		self.assertEqual("Peki geçen ay?", messages[-1]["content"])

	def test_invalid_history_goes_to_the_conductor(self):
		model = FakeModel(LAST_MONTH_SALES)
		self.assertIsNone(router(model, FakeSource()).route(QUESTION, [{"role": "system", "content": "x"}]))
		self.assertEqual([], model.calls)

	def test_model_error_is_logged(self):
		errors = []
		routed = router(FakeModel(TimeoutError("slow")), FakeSource(), log_error=errors.append).route(
			QUESTION
		)
		self.assertIsNone(routed)
		self.assertEqual(["TimeoutError"], [type(error).__name__ for error in errors])


MEMBER = "member@cc-p376.example.test"
REPORT = SimpleNamespace(
	name=SALES, ref_doctype="Sales Invoice", report_type="Script Report", prepared_report=0, add_total_row=0
)
TOTAL_ROWS = [
	{"currency": "TRY", "grand_total": 10},
	{"currency": "TRY", "grand_total": 5},
	{"currency": "TRY", "grand_total": 15},
]


class FakeFrappe(types.ModuleType):
	"""Stands in for `frappe`. It reads the declared reports from `declared_hooks`."""

	def __init__(self, declared_hooks):
		super().__init__("frappe")
		self.declared_hooks = list(declared_hooks)

	def get_hooks(self, name):
		return list(self.declared_hooks) if name == rq.HOOK else []


def fake_frappe(hooks=(), conf=None):
	frappe = FakeFrappe(hooks)
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.ValidationError = type("ValidationError", (Exception,), {})
	frappe.flags = SimpleNamespace(mute_messages=False)
	frappe.session = SimpleNamespace(user=MEMBER)
	frappe.local = SimpleNamespace(lang="tr")
	frappe.conf = conf or {}
	frappe._ = lambda message, lang=None, context=None: message
	frappe.format_value = lambda number, df: str(number)
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.getdate = lambda: TODAY
	frappe.utils = frappe_utils
	return {"frappe": frappe, "frappe.utils": frappe_utils}


@contextmanager
def site_modules(hooks=(), conf=None, **ai_modules):
	"""Fake `frappe` and fake `platform_core.ai` modules for the Frappe side of the router."""
	import platform_core.ai as package

	named = {f"platform_core.ai.{name}": module for name, module in ai_modules.items()}
	with ExitStack() as stack:
		stack.enter_context(patch.dict(sys.modules, {**fake_frappe(hooks, conf), **named}))
		for name, module in ai_modules.items():
			stack.enter_context(patch.object(package, name, module, create=True))
		yield


def fake_module(name, **members):
	module = types.ModuleType(name)
	vars(module).update(members)
	return module


class FakeRunner:
	def __init__(self, report):
		self.report = report

	def check(self, user, report_name):
		return self.report

	def narrow(self, user, report, columns, rows):
		return list(rows)


class FakeAccessApi:
	def __init__(self, output, companies=("Demo TR",), error=None):
		self.output, self.companies, self.error = output, companies, error

	def execute_panel_report(self, report_name, filters):
		if self.error:
			raise self.error
		return self.output

	def panel_report_companies(self, user, columns):
		return self.companies


def site_source(report, output, errors=None, **api):
	return rq.SiteReportSource(
		MEMBER,
		panel_runner=FakeRunner(report),
		access_api=FakeAccessApi(output, **api),
		blocked_doctypes=frozenset(),
		column_guard=lambda report, columns, value_field: None,
		log_error=(errors if errors is not None else []).append,
	)


class SiteReportSourceTest(unittest.TestCase):
	"""The Frappe report path of the router, with a fake Frappe and a fake panel runner."""

	def setUp(self):
		stack = ExitStack()
		stack.enter_context(site_modules())
		self.addCleanup(stack.close)

	def output(self, rows, add_total_row=0):
		return {"columns": [CURRENCY, AMOUNT], "result": rows, "add_total_row": add_total_row}

	def test_custom_report_is_refused(self):
		source = site_source(
			SimpleNamespace(**{**vars(REPORT), "report_type": "Custom Report"}), self.output([])
		)
		self.assertFalse(source.may_run(CATALOG[0]))
		with self.assertRaises(rq.ReportRefusedError):
			source.run(CATALOG[0], {})

	def test_total_row_follows_the_report_output(self):
		_columns, rows, _companies = site_source(REPORT, self.output(TOTAL_ROWS, 1)).run(CATALOG[0], {})
		self.assertEqual(TOTAL_ROWS[:2], rows)
		with_flag = SimpleNamespace(**{**vars(REPORT), "add_total_row": 1})
		_columns, rows, _companies = site_source(with_flag, self.output(TOTAL_ROWS[:2])).run(CATALOG[0], {})
		self.assertEqual(TOTAL_ROWS[:2], rows)

	def test_unexpected_report_error_is_logged_by_type_and_refused(self):
		errors = []
		source = site_source(REPORT, {}, errors, error=KeyError("customer secret"))
		with self.assertRaises(rq.ReportRefusedError):
			source.run(CATALOG[0], {})
		self.assertEqual(["KeyError"], [type(error).__name__ for error in errors])

	def test_company_scope_of_the_run(self):
		_columns, _rows, companies = site_source(REPORT, self.output(TOTAL_ROWS[:2])).run(CATALOG[0], {})
		self.assertEqual(("Demo TR",), companies)
		with self.assertRaises(rq.ReportRefusedError):
			site_source(REPORT, self.output(TOTAL_ROWS[:2]), companies=[]).run(CATALOG[0], {})


class SiteEntryTest(unittest.TestCase):
	"""`site_router` and `ask`, the entry the conductor endpoint calls."""

	def conductor_module(self, model):
		@contextmanager
		def scope():
			yield "conversation-1"

		return fake_module(
			"conductor",
			CONDUCTOR_TOOL_NAME="conductor",
			GatewayConductorModel=lambda: model,
			_open_conversation_scope=scope,
		)

	def test_site_router_reads_the_hook_and_the_limits(self):
		logged = []
		errors = fake_module("errors", log_tool_error=lambda tool, error: logged.append(type(error).__name__))
		hooks = [
			{"report": SALES, "description": "Sales.", "value_field": "grand_total"},
			{"report": "Broken"},
		]
		model = FakeModel(LAST_MONTH_SALES)
		conf = {"ai_conductor_limits": {"max_steps": 0}}
		with site_modules(hooks, conf, conductor=self.conductor_module(model), errors=errors):
			built = rq.site_router()
			self.assertEqual([SALES], [entry.report for entry in built.catalog])
			self.assertIsNone(built.route(QUESTION))
		self.assertEqual([], model.calls)
		self.assertEqual(["InvalidDeclarationError", "InvalidLimitsError"], logged)
		with site_modules(conductor=self.conductor_module(model), errors=errors):
			self.assertIsNone(rq.site_router())

	def test_ask_answers_from_the_report(self):
		checked = []
		access = fake_module("access", require_human=lambda stage, tool: checked.append(stage))
		with site_modules(access=access, conductor=self.conductor_module(None)):
			answer = rq.ask(
				QUESTION, "[]", router_factory=lambda: router(FakeModel(LAST_MONTH_SALES), FakeSource())
			)
		self.assertEqual(["call"], checked)
		self.assertEqual("conversation-1", answer["conversation_id"])
		self.assertEqual("5499.75", answer["report"]["value"])
		self.assertEqual(1, answer["budget"]["used"]["steps"])

	def test_ask_hands_other_questions_to_the_conductor_with_the_shared_budget(self):
		handed = []
		access = fake_module("access", require_human=lambda stage, tool: None)
		built = router(
			FakeModel({"kind": "other", "language": "tr"}),
			FakeSource(),
			limits_reader=lambda: RequestLimits(max_seconds=30.0),
		)
		with site_modules(access=access, conductor=self.conductor_module(None)):
			answer = rq.ask(
				"Merhaba", [], router_factory=lambda: built, handoff=lambda *call: handed.append(call) or {}
			)
			rq.ask(
				"Merhaba", None, router_factory=lambda: None, handoff=lambda *call: handed.append(call) or {}
			)
		self.assertEqual({}, answer)
		self.assertEqual(("Merhaba", []), handed[0][:2])
		self.assertTrue(0 < handed[0][2].max_seconds <= 30.0)
		self.assertEqual(("Merhaba", None, None), handed[1])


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
