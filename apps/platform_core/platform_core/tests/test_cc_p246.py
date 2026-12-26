# SPDX-License-Identifier: MIT
"""CC-P246: the panel runs a report and downloads the PDF of a record (requirement G-72).

Expected behaviour comes from task CC-P246:

- The panel allow list holds a report run endpoint and a PDF download endpoint.
- The report run endpoint asks the `GuardedReport` gate. A heavy report goes to the "reports" queue.
- The PDF endpoint checks the record permission and the print format.
- CC-P246-A: a permitted user runs a report. Only the rows of the user's own company come back.
- CC-P246-B: a user without permission asks for the PDF of a record. The server answers 403.

Each test builds its own `CCP246Sandbox`: one trial site "cc-p246" with synthetic users, companies,
reports and records. Both samples run through the product entry points in
`platform_core.api.reports`. Only the Frappe framework boundary is stood in, so the tests run
without a bench. All data is synthetic.
"""

import ast
import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[2]
HOOKS = PACKAGE / "hooks.py"
CONTRACT = ROOT / "contracts" / "platform_core-reports.openapi.yaml"
RUN_METHOD = "platform_core.api.reports.run_report"
PDF_METHOD = "platform_core.api.reports.download_pdf"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

SITE = "cc-p246.test"
COMPANY_A = "CC P246 Trial A Ltd"
COMPANY_B = "CC P246 Trial B Ltd"
ACCOUNTANT_A = "accountant.a@cc-p246.test"
VIEWER_B = "viewer.b@cc-p246.test"
OUTSIDER = "outsider@cc-p246.test"
SALES_REPORT = "CC P246 Sales Summary"
HEAVY_REPORT = "CC P246 Yearly Ledger"
RECORD_DOCTYPE = "CC P246 Order"
RECORD_A = "ORD-A-0001"
PRINT_FORMAT = "CC P246 Order Print"


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _decorator(*_args, **_kwargs):
	return lambda function: function


class StandInPermissionError(Exception):
	"""Frappe answers this error with HTTP 403 (`frappe.exceptions.PermissionError`)."""

	http_status_code = 403


class StandInValidationError(Exception):
	http_status_code = 417


class StandInDoesNotExistError(StandInValidationError):
	http_status_code = 404


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework boundary when no Frappe bench is installed."""
	frappe_mod = _module(
		"frappe",
		whitelist=_decorator,
		_=lambda text, context=None: text,
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		DoesNotExistError=StandInDoesNotExistError,
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _module("platform_core.shell.http", require_session=None),
	}


def _load():
	names = ("platform_core.api.reports", "platform_core.access.panel_reports")
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


reports_api, panel_reports = _load()


class SiteCache:
	def __init__(self):
		self.values = {}

	def get_value(self, key, *args, **kwargs):
		return self.values.get(key)

	def set_value(self, key, cached, *args, **kwargs):
		self.values[key] = json.loads(json.dumps(cached))


class Report(SimpleNamespace):
	def __init__(self, permitted_roles, **values):
		super().__init__(**values)
		self.permitted_roles = set(permitted_roles)
		self.site = None

	def is_permitted(self):
		return bool(self.permitted_roles & set(self.site.roles[self.site.frappe.session.user]))


class CCP246Sandbox:
	"""One isolated cc-p246 trial site. Company A and company B share it."""

	def __init__(self):
		self.roles = {
			ACCOUNTANT_A: ["Accounts User"],
			VIEWER_B: ["Accounts User"],
			OUTSIDER: ["Website User"],
		}
		self.user_companies = {ACCOUNTANT_A: [COMPANY_A], VIEWER_B: [COMPANY_B], OUTSIDER: [COMPANY_A]}
		self.reports = {
			SALES_REPORT: Report(
				{"Accounts User"},
				name=SALES_REPORT,
				ref_doctype=RECORD_DOCTYPE,
				report_type="Query Report",
				prepared_report=0,
			),
			HEAVY_REPORT: Report(
				{"Accounts User"},
				name=HEAVY_REPORT,
				ref_doctype=RECORD_DOCTYPE,
				report_type="Script Report",
				prepared_report=1,
			),
		}
		for report in self.reports.values():
			report.site = self
		# The report's own SQL reads every company. The rows of both companies come back from it.
		self.report_rows = [
			{"order": "ORD-A-0001", "company": COMPANY_A, "amount": 1250.0},
			{"order": "ORD-B-0001", "company": COMPANY_B, "amount": 990.0},
			{"order": "ORD-A-0002", "company": COMPANY_A, "amount": 310.5},
			{"order": "ORD-X-0001", "company": None, "amount": 1.0},
		]
		self.records = {(RECORD_DOCTYPE, RECORD_A): SimpleNamespace(doctype=RECORD_DOCTYPE, name=RECORD_A)}
		# Record rights: the accountant of company A reads and prints the order of company A.
		self.record_rights = {(ACCOUNTANT_A, RECORD_DOCTYPE, RECORD_A): {"read", "print"}}
		self.print_formats = {
			PRINT_FORMAT: {
				"name": PRINT_FORMAT,
				"doc_type": RECORD_DOCTYPE,
				"disabled": 0,
				"raw_printing": 0,
				"print_format_for": "DocType",
			},
			"CC P246 Invoice Print": {
				"name": "CC P246 Invoice Print",
				"doc_type": "CC P246 Invoice",
				"disabled": 0,
				"raw_printing": 0,
				"print_format_for": "DocType",
			},
			"CC P246 Old Print": {
				"name": "CC P246 Old Print",
				"doc_type": RECORD_DOCTYPE,
				"disabled": 1,
				"raw_printing": 0,
				"print_format_for": "DocType",
			},
		}
		self.guard_calls = []
		self.enqueued = []
		self.rendered = []
		self.denied_reports = set()
		self.hide_company_column = False
		self.frappe = SimpleNamespace(
			session=SimpleNamespace(user=ACCOUNTANT_A),
			local=SimpleNamespace(site=SITE, response={}, response_headers={}),
			cache=SiteCache(),
			form_dict={},
			PermissionError=StandInPermissionError,
			ValidationError=StandInValidationError,
			DoesNotExistError=StandInDoesNotExistError,
			_=lambda text, context=None: text,
			throw=self._throw,
			get_doc=self._get_doc,
			has_permission=self._has_permission,
			get_roles=lambda user=None: list(self.roles.get(user or self.frappe.session.user, [])),
			enqueue=self._enqueue,
			get_print=self._get_print,
			db=SimpleNamespace(get_value=self._db_value),
			get_meta=self._meta,
		)

	@staticmethod
	def _throw(message, error=StandInValidationError):
		raise error(message)

	def _get_doc(self, doctype, name):
		if doctype == "Report" and name in self.reports:
			return self.reports[name]
		if (doctype, name) in self.records:
			return self.records[(doctype, name)]
		raise StandInDoesNotExistError(f"{doctype} {name} not found")

	def _has_permission(self, doctype, ptype="read", doc=None, user=None, **_kwargs):
		user = user or self.frappe.session.user
		if doc is None:
			# Document type right: both report users hold the report right of the order type.
			return ptype == "report" and "Accounts User" in self.roles.get(user, [])
		return ptype in self.record_rights.get((user, doctype, doc.name), set())

	def _db_value(self, doctype, name, fields, as_dict=False):
		if doctype == "Print Format":
			row = self.print_formats.get(name)
			return SimpleNamespace(**row) if row else None
		return None

	def _enqueue(self, method, queue="default", **kwargs):
		self.enqueued.append({"method": method, "queue": queue, "kwargs": kwargs})

	def _get_print(self, doctype, name, print_format=None, doc=None, as_pdf=False, **_kwargs):
		self.rendered.append((doctype, name, print_format, as_pdf))
		return b"%PDF-1.7 synthetic cc-p246"

	def _guard(self, report_name, user=None):
		self.guard_calls.append((report_name, user))
		if report_name in self.denied_reports:
			raise StandInPermissionError("The report gate refused the report.")

	def _meta(self, doctype):
		# The order type belongs to a company: it has a link field to "Company".
		fields = []
		if doctype == RECORD_DOCTYPE:
			fields = [
				SimpleNamespace(fieldname="customer", fieldtype="Data", options=None),
				SimpleNamespace(fieldname="company", fieldtype="Link", options="Company"),
			]
		return SimpleNamespace(default_print_format=None, fields=fields)

	def _run_report(self, report_name, filters=None, ignore_prepared_report=False, **_kwargs):
		# The real path is `frappe.desk.query_report.run`, which reaches `GuardedReport`.
		# Frappe returns every column as a dictionary (`get_column_as_dict`) and every row as a
		# dictionary (`normalize_result`), `frappe/desk/query_report.py:127`.
		self._guard(report_name, self.frappe.session.user)
		columns = [
			{"fieldname": "order", "fieldtype": "Link", "options": RECORD_DOCTYPE},
			{"fieldname": "company", "fieldtype": "Link", "options": "Company"},
			{"fieldname": "amount", "fieldtype": "Currency"},
		]
		rows = [dict(row) for row in self.report_rows]
		if self.hide_company_column:
			columns = [column for column in columns if column["fieldname"] != "company"]
			rows = [{field: cell for field, cell in row.items() if field != "company"} for row in rows]
		return {"columns": columns, "result": rows}

	def _require_session(self):
		# `platform_core.shell.http.require_session` refuses a request without a signed-in session.
		if self.frappe.session.user == "Guest":
			raise StandInPermissionError("Log in to access this resource.")
		return self.frappe.session.user

	def _companies(self, user):
		return list(self.user_companies.get(user, []))

	def call(self, user, endpoint, **arguments):
		"""Call a whitelisted panel endpoint the way Frappe does for a signed-in user."""
		self.frappe.session.user = user
		self.frappe.form_dict = dict(arguments)
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe": self.frappe}))
			for module in (reports_api, panel_reports):
				stack.enter_context(patch.object(module, "frappe", self.frappe))
			stack.enter_context(patch.object(reports_api, "require_session", self._require_session))
			stack.enter_context(patch.object(panel_reports, "report_gate", self._guard))
			stack.enter_context(patch.object(panel_reports, "execute_report", self._run_report))
			stack.enter_context(patch.object(panel_reports, "user_companies", self._companies))
			function = getattr(reports_api, endpoint)
			entry = getattr(function, "__wrapped__", function)
			return entry(**arguments)

	def run_queued_job(self, job):
		"""Run a queued job the way the Frappe worker does: as the user who queued it."""
		owner = job["kwargs"]["owner"]
		self.frappe.session.user = owner
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe": self.frappe}))
			stack.enter_context(patch.object(panel_reports, "frappe", self.frappe))
			stack.enter_context(patch.object(panel_reports, "report_gate", self._guard))
			stack.enter_context(patch.object(panel_reports, "execute_report", self._run_report))
			stack.enter_context(patch.object(panel_reports, "user_companies", self._companies))
			panel_reports.run_queued_report(**job["kwargs"])


class TestCCP246PanelReports(unittest.TestCase):
	def test_cc_p246_a_permitted_user_gets_only_own_company_rows(self):
		sandbox = CCP246Sandbox()

		answer = sandbox.call(ACCOUNTANT_A, "run_report", report_name=SALES_REPORT, filters={})

		self.assertEqual(answer["status"], "done")
		self.assertEqual([row["order"] for row in answer["result"]], ["ORD-A-0001", "ORD-A-0002"])
		self.assertEqual({row["company"] for row in answer["result"]}, {COMPANY_A})
		# The GuardedReport gate was asked before the report ran.
		self.assertIn((SALES_REPORT, ACCOUNTANT_A), sandbox.guard_calls)

	def test_cc_p246_b_user_without_permission_gets_403_for_a_record_pdf(self):
		sandbox = CCP246Sandbox()

		with self.assertRaises(StandInPermissionError) as refused:
			sandbox.call(OUTSIDER, "download_pdf", doctype=RECORD_DOCTYPE, name=RECORD_A)

		self.assertEqual(refused.exception.http_status_code, 403)
		self.assertEqual(sandbox.rendered, [])
		self.assertNotIn("filecontent", sandbox.frappe.local.response)

	def test_permitted_user_downloads_the_pdf_with_the_print_format_of_the_record_type(self):
		sandbox = CCP246Sandbox()

		sandbox.call(
			ACCOUNTANT_A, "download_pdf", doctype=RECORD_DOCTYPE, name=RECORD_A, print_format=PRINT_FORMAT
		)

		response = sandbox.frappe.local.response
		self.assertEqual(response["type"], "pdf")
		self.assertEqual(response["filename"], "ORD-A-0001.pdf")
		self.assertTrue(response["filecontent"].startswith(b"%PDF"))
		self.assertEqual(sandbox.rendered, [(RECORD_DOCTYPE, RECORD_A, PRINT_FORMAT, True)])
		self.assertEqual(sandbox.frappe.local.response_headers["Cache-Control"], "private, no-store")

	def test_print_format_of_another_type_or_a_disabled_one_is_refused(self):
		for print_format in ("CC P246 Invoice Print", "CC P246 Old Print", "CC P246 Missing Print"):
			with self.subTest(print_format=print_format):
				sandbox = CCP246Sandbox()
				with self.assertRaises(StandInPermissionError):
					sandbox.call(
						ACCOUNTANT_A,
						"download_pdf",
						doctype=RECORD_DOCTYPE,
						name=RECORD_A,
						print_format=print_format,
					)
				self.assertEqual(sandbox.rendered, [])

	def test_missing_record_answers_403_and_does_not_reveal_it(self):
		sandbox = CCP246Sandbox()
		with self.assertRaises(StandInPermissionError):
			sandbox.call(ACCOUNTANT_A, "download_pdf", doctype=RECORD_DOCTYPE, name="ORD-A-9999")

	def test_report_refused_by_the_gate_returns_no_rows(self):
		sandbox = CCP246Sandbox()
		sandbox.denied_reports.add(SALES_REPORT)
		with self.assertRaises(StandInPermissionError):
			sandbox.call(ACCOUNTANT_A, "run_report", report_name=SALES_REPORT)

	def test_user_without_the_report_role_is_refused(self):
		sandbox = CCP246Sandbox()
		with self.assertRaises(StandInPermissionError):
			sandbox.call(OUTSIDER, "run_report", report_name=SALES_REPORT)
		self.assertEqual(sandbox.guard_calls, [])

	def test_heavy_report_goes_to_the_reports_queue_and_only_its_owner_reads_it(self):
		sandbox = CCP246Sandbox()

		queued = sandbox.call(ACCOUNTANT_A, "run_report", report_name=HEAVY_REPORT, filters='{"year": 2026}')

		self.assertEqual(queued["status"], "queued")
		self.assertEqual(len(sandbox.enqueued), 1)
		job = sandbox.enqueued[0]
		self.assertEqual(job["queue"], "reports")
		self.assertEqual(job["method"], "platform_core.access.panel_reports.run_queued_report")
		self.assertEqual(job["kwargs"]["filters"], {"year": 2026})
		waiting = sandbox.call(ACCOUNTANT_A, "run_report", job_id=queued["job_id"])
		self.assertEqual(waiting["status"], "queued")

		sandbox.run_queued_job(job)

		done = sandbox.call(ACCOUNTANT_A, "run_report", job_id=queued["job_id"])
		self.assertEqual(done["status"], "done")
		self.assertEqual({row["company"] for row in done["result"]}, {COMPANY_A})
		with self.assertRaises(StandInPermissionError):
			sandbox.call(VIEWER_B, "run_report", job_id=queued["job_id"])

	def test_queued_job_asks_the_gate_again(self):
		sandbox = CCP246Sandbox()
		queued = sandbox.call(ACCOUNTANT_A, "run_report", report_name=HEAVY_REPORT)
		sandbox.denied_reports.add(HEAVY_REPORT)

		sandbox.run_queued_job(sandbox.enqueued[0])

		answer = sandbox.call(ACCOUNTANT_A, "run_report", job_id=queued["job_id"])
		self.assertEqual(answer["status"], "refused")
		self.assertNotIn("result", answer)

	def test_company_report_without_a_company_column_is_refused(self):
		# The order type belongs to a company, but the rows do not show which one. Nothing returns.
		sandbox = CCP246Sandbox()
		sandbox.hide_company_column = True
		with self.assertRaises(StandInPermissionError):
			sandbox.call(ACCOUNTANT_A, "run_report", report_name=SALES_REPORT)

	def test_queued_result_is_refused_after_the_report_role_is_removed(self):
		sandbox = CCP246Sandbox()
		queued = sandbox.call(ACCOUNTANT_A, "run_report", report_name=HEAVY_REPORT)
		sandbox.run_queued_job(sandbox.enqueued[0])
		sandbox.roles[ACCOUNTANT_A] = ["Website User"]

		with self.assertRaises(StandInPermissionError):
			sandbox.call(ACCOUNTANT_A, "run_report", job_id=queued["job_id"])

	def test_queued_result_follows_the_current_companies_of_the_user(self):
		sandbox = CCP246Sandbox()
		queued = sandbox.call(ACCOUNTANT_A, "run_report", report_name=HEAVY_REPORT)
		sandbox.run_queued_job(sandbox.enqueued[0])
		sandbox.user_companies[ACCOUNTANT_A] = []

		answer = sandbox.call(ACCOUNTANT_A, "run_report", job_id=queued["job_id"])
		self.assertEqual(answer["status"], "done")
		self.assertEqual(answer["result"], [])

	def test_user_without_a_company_gets_no_company_rows(self):
		sandbox = CCP246Sandbox()
		sandbox.user_companies[ACCOUNTANT_A] = []
		answer = sandbox.call(ACCOUNTANT_A, "run_report", report_name=SALES_REPORT)
		self.assertEqual(answer["result"], [])


class TestCCP246PanelContract(unittest.TestCase):
	def test_both_endpoints_are_on_the_panel_allow_list(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		allowed = next(
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign)
			and any(getattr(target, "id", None) == "website_user_allowed_methods" for target in node.targets)
		)
		self.assertIn(RUN_METHOD, allowed)
		self.assertIn(PDF_METHOD, allowed)

	def test_contract_describes_both_endpoints(self):
		text = CONTRACT.read_text(encoding="utf-8")
		self.assertIn("/api/method/" + RUN_METHOD + ":", text)
		self.assertIn("/api/method/" + PDF_METHOD + ":", text)
		self.assertIn('"403"', text)


if __name__ == "__main__":
	unittest.main()
