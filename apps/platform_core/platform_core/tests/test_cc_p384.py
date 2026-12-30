# SPDX-License-Identifier: MIT
"""CC-P384: authorized reading of company invoices, payments and party current account summaries.

Expected behaviour from task CC-P384 and `contracts/erpnext_bridge.openapi.yaml`:

- Trial site `cc-p384` has ERPNext and `erpnext_bridge` installed and holds a partially paid invoice.
- Current account summary reads debit/credit and remaining balance directly from ERPNext 16 built-in
  `Accounts Receivable Summary` and `Accounts Payable Summary` reports without separate calculation,
  and writes currency and period in the response.
- CC-P384-A: opening the account of a customer with a partially paid invoice returns the exact
  remaining amount (`outstanding_amount`) reported by ERPNext.
- CC-P384-B: an unauthorized caller (guest, unprivileged user, foreign company user on the same
  tenant site, or report-denied user) is refused with 403 (`PermissionError`) and sees no amount.
- Ledger entries (`GL Entry`, `Payment Ledger Entry`) are never modified.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p384 -v)
"""

from __future__ import annotations

import ast
import copy
import importlib
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
CORE_APP = REPO / "apps" / "platform_core"
BRIDGE_APP = REPO / "apps" / "erpnext_bridge"
for app_path in (CORE_APP, BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

SITE_NAME = "cc-p384.example.test"
COMPANY_ALPHA = "Demo Sirket A"
COMPANY_BETA = "Demo Sirket B"
CUSTOMER_ALPHA = "Demo Musteri AS"
CUSTOMER_BETA = "Baska Sirket Musterisi AS"
SUPPLIER_ALPHA = "Demo Tedarikci AS"
ACCOUNTANT_ALPHA = "accountant@cc-p384.example.test"
ACCOUNTANT_BETA = "other-company@cc-p384.example.test"
STAFF_NO_FINANCE = "staff@cc-p384.example.test"

SALES_INVOICE_ALPHA = "ACC-SINV-2026-00001"
SALES_INVOICE_BETA = "ACC-SINV-2026-00009"
PURCHASE_INVOICE_ALPHA = "ACC-PINV-2026-00002"
CUSTOMER_PAYMENT_ALPHA = "ACC-PAY-2026-00001"
SUPPLIER_PAYMENT_ALPHA = "ACC-PAY-2026-00002"

SENSITIVE_AMOUNTS = ("2500", "1600", "900", "1800", "1100", "700", "5000")


class FakePermissionError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeDoesNotExistError(Exception):
	http_status_code = 404


class TrialRecord:
	"""In-memory Frappe document. Like `frappe.model.document.Document` it is not a dict: fields are read
	as attributes or with `get`, `record["field"]` fails, and child rows are documents too."""

	def __init__(self, site: AccountingTrialSite, fields: dict):
		self._site = site
		self._fields = {
			key: [TrialRecord(site, row) for row in stored]
			if isinstance(stored, list) and all(isinstance(row, dict) for row in stored)
			else stored
			for key, stored in fields.items()
		}

	def get(self, key: str, default: object = None) -> object:
		return self._fields.get(key, default)

	def __getattr__(self, key: str):
		if key.startswith("_") or key not in self._fields:
			raise AttributeError(key)
		return self._fields[key]

	def check_permission(self, ptype: str = "read") -> None:
		self._site.has_permission(self.doctype, ptype, doc=self, throw=True)


class TrialReportRecord(TrialRecord):
	"""In-memory Frappe `Report` document supporting `is_permitted()`."""

	def is_permitted(self) -> bool:
		return self._site.user in self.get("permitted_users", set())


def _matches_filters(record: dict, filters: dict) -> bool:
	for field_name, condition in filters.items():
		stored = record.get(field_name)
		if isinstance(condition, list | tuple) and len(condition) == 2 and condition[0] == "between":
			lower_bound, upper_bound = condition[1]
			if stored is None or not (str(lower_bound) <= str(stored) <= str(upper_bound)):
				return False
		elif stored != condition:
			return False
	return True


class TrialDatabase:
	"""Read-only database view for the `cc-p384` trial site."""

	def __init__(self, site: AccountingTrialSite):
		self._site = site

	def get_value(self, doctype: str, doc_name: object, fields: object, as_dict: bool = False):
		row = self._site.tables.get(doctype, {}).get(str(doc_name))
		if row is None:
			return None
		if isinstance(fields, str):
			return row.get(fields)
		field_names = list(fields)
		if as_dict:
			return {field_name: row.get(field_name) for field_name in field_names}
		return [row.get(field_name) for field_name in field_names]


class AccountingTrialSite:
	"""Isolated `cc-p384` trial site with ERPNext 16 reports, two companies and partial payments."""

	def __init__(self):
		self.name = SITE_NAME
		self.installed_apps = ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		self.user = ACCOUNTANT_ALPHA
		self.response_headers: dict[str, str] = {}
		self.report_calls: list[tuple[str, dict]] = []
		self.denied_gate_reports: set[str] = set()
		self.report_balance_overrides: dict[tuple[str, str], str] = {}
		self.tables: dict[str, dict[str, dict]] = {
			"Company": {
				COMPANY_ALPHA: {
					"doctype": "Company",
					"name": COMPANY_ALPHA,
					"default_currency": "TRY",
				},
				COMPANY_BETA: {
					"doctype": "Company",
					"name": COMPANY_BETA,
					"default_currency": "TRY",
				},
			},
			"Customer": {
				CUSTOMER_ALPHA: {
					"doctype": "Customer",
					"name": CUSTOMER_ALPHA,
					"customer_name": CUSTOMER_ALPHA,
					"company": COMPANY_ALPHA,
					"default_currency": "TRY",
				},
				CUSTOMER_BETA: {
					"doctype": "Customer",
					"name": CUSTOMER_BETA,
					"customer_name": CUSTOMER_BETA,
					"company": COMPANY_BETA,
					"default_currency": "TRY",
				},
			},
			"Supplier": {
				SUPPLIER_ALPHA: {
					"doctype": "Supplier",
					"name": SUPPLIER_ALPHA,
					"supplier_name": SUPPLIER_ALPHA,
					"company": COMPANY_ALPHA,
					"default_currency": "TRY",
				},
			},
			"Sales Invoice": {
				SALES_INVOICE_ALPHA: {
					"doctype": "Sales Invoice",
					"name": SALES_INVOICE_ALPHA,
					"company": COMPANY_ALPHA,
					"customer": CUSTOMER_ALPHA,
					"posting_date": "2026-12-10",
					"due_date": "2027-01-10",
					"currency": "TRY",
					"grand_total": 2500.0,
					"outstanding_amount": 1600.0,
					"status": "Partly Paid",
					"docstatus": 1,
				},
				SALES_INVOICE_BETA: {
					"doctype": "Sales Invoice",
					"name": SALES_INVOICE_BETA,
					"company": COMPANY_BETA,
					"customer": CUSTOMER_BETA,
					"posting_date": "2026-12-11",
					"due_date": "2027-01-11",
					"currency": "TRY",
					"grand_total": 5000.0,
					"outstanding_amount": 5000.0,
					"status": "Unpaid",
					"docstatus": 1,
				},
			},
			"Purchase Invoice": {
				PURCHASE_INVOICE_ALPHA: {
					"doctype": "Purchase Invoice",
					"name": PURCHASE_INVOICE_ALPHA,
					"company": COMPANY_ALPHA,
					"supplier": SUPPLIER_ALPHA,
					"posting_date": "2026-12-12",
					"due_date": "2027-01-12",
					"currency": "TRY",
					"grand_total": 1800.0,
					"outstanding_amount": 1100.0,
					"status": "Partly Paid",
					"docstatus": 1,
				},
			},
			"Payment Entry": {
				CUSTOMER_PAYMENT_ALPHA: {
					"doctype": "Payment Entry",
					"name": CUSTOMER_PAYMENT_ALPHA,
					"company": COMPANY_ALPHA,
					"payment_type": "Receive",
					"party_type": "Customer",
					"party": CUSTOMER_ALPHA,
					"posting_date": "2026-12-18",
					"paid_amount": 900.0,
					"received_amount": 900.0,
					"unallocated_amount": 0.0,
					"paid_from_account_currency": "TRY",
					"paid_to_account_currency": "TRY",
					"reference_no": "TR-EFT-2026-001",
					"status": "Submitted",
					"docstatus": 1,
					"references": [
						{
							"reference_doctype": "Sales Invoice",
							"reference_name": SALES_INVOICE_ALPHA,
							"allocated_amount": 900.0,
						}
					],
				},
				SUPPLIER_PAYMENT_ALPHA: {
					"doctype": "Payment Entry",
					"name": SUPPLIER_PAYMENT_ALPHA,
					"company": COMPANY_ALPHA,
					"payment_type": "Pay",
					"party_type": "Supplier",
					"party": SUPPLIER_ALPHA,
					"posting_date": "2026-12-20",
					"paid_amount": 700.0,
					"received_amount": 700.0,
					"unallocated_amount": 0.0,
					"paid_from_account_currency": "TRY",
					"paid_to_account_currency": "TRY",
					"reference_no": "TR-EFT-2026-002",
					"status": "Submitted",
					"docstatus": 1,
					"references": [
						{
							"reference_doctype": "Purchase Invoice",
							"reference_name": PURCHASE_INVOICE_ALPHA,
							"allocated_amount": 700.0,
						}
					],
				},
			},
			"GL Entry": {
				"ACC-GLE-2026-00001": {
					"doctype": "GL Entry",
					"name": "ACC-GLE-2026-00001",
					"company": COMPANY_ALPHA,
					"party_type": "Customer",
					"party": CUSTOMER_ALPHA,
					"debit": 2500.0,
					"credit": 0.0,
					"voucher_type": "Sales Invoice",
					"voucher_no": SALES_INVOICE_ALPHA,
				},
				"ACC-GLE-2026-00002": {
					"doctype": "GL Entry",
					"name": "ACC-GLE-2026-00002",
					"company": COMPANY_ALPHA,
					"party_type": "Customer",
					"party": CUSTOMER_ALPHA,
					"debit": 0.0,
					"credit": 900.0,
					"voucher_type": "Payment Entry",
					"voucher_no": CUSTOMER_PAYMENT_ALPHA,
				},
			},
			"Payment Ledger Entry": {
				"ACC-PLE-2026-00001": {
					"doctype": "Payment Ledger Entry",
					"name": "ACC-PLE-2026-00001",
					"company": COMPANY_ALPHA,
					"party_type": "Customer",
					"party": CUSTOMER_ALPHA,
					"amount": 2500.0,
					"against_voucher_no": SALES_INVOICE_ALPHA,
				},
				"ACC-PLE-2026-00002": {
					"doctype": "Payment Ledger Entry",
					"name": "ACC-PLE-2026-00002",
					"company": COMPANY_ALPHA,
					"party_type": "Customer",
					"party": CUSTOMER_ALPHA,
					"amount": -900.0,
					"against_voucher_no": SALES_INVOICE_ALPHA,
				},
			},
			"Report": {
				"Accounts Receivable Summary": {
					"doctype": "Report",
					"name": "Accounts Receivable Summary",
					"ref_doctype": "Sales Invoice",
					"report_type": "Script Report",
					"permitted_users": {ACCOUNTANT_ALPHA, ACCOUNTANT_BETA},
				},
				"Accounts Payable Summary": {
					"doctype": "Report",
					"name": "Accounts Payable Summary",
					"ref_doctype": "Purchase Invoice",
					"report_type": "Script Report",
					"permitted_users": {ACCOUNTANT_ALPHA, ACCOUNTANT_BETA},
				},
			},
		}
		accounting_types = ("Sales Invoice", "Purchase Invoice", "Payment Entry")
		self.permissions: dict[str, dict[str, set[str]]] = {
			ACCOUNTANT_ALPHA: {
				"Company": {"read"},
				"Customer": {"read"},
				"Supplier": {"read"},
				**{dt: {"read", "report"} for dt in accounting_types},
			},
			ACCOUNTANT_BETA: {
				"Company": {"read"},
				"Customer": {"read"},
				"Supplier": {"read"},
				**{dt: {"read", "report"} for dt in accounting_types},
			},
			STAFF_NO_FINANCE: {
				"Company": {"read"},
				"Customer": {"read"},
			},
			"Guest": {},
		}
		self.allowed_companies: dict[str, set[str]] = {
			ACCOUNTANT_ALPHA: {COMPANY_ALPHA},
			ACCOUNTANT_BETA: {COMPANY_BETA},
			STAFF_NO_FINANCE: {COMPANY_ALPHA},
			"Guest": set(),
		}

	def _record_company(self, doctype: str, doc: object) -> str | None:
		if doc is None:
			return None
		if isinstance(doc, str):
			if doctype == "Company":
				return doc
			stored = self.tables.get(doctype, {}).get(doc)
			return stored.get("company") if stored else None
		if isinstance(doc, dict | TrialRecord):
			if doctype == "Company":
				return doc.get("name")
			return doc.get("company")
		return None

	def has_permission(
		self,
		doctype: str,
		ptype: str = "read",
		doc: object = None,
		user: str | None = None,
		throw: bool = False,
		ignore_share_permissions: bool = False,
	) -> bool:
		# This site shares no record, so `ignore_share_permissions` changes nothing here (CC-P387).
		caller = user or self.user
		allowed = ptype in self.permissions.get(caller, {}).get(doctype, set())
		if allowed and doc is not None:
			owner_company = self._record_company(doctype, doc)
			if owner_company and owner_company not in self.allowed_companies.get(caller, set()):
				allowed = False
		if not allowed and throw:
			raise FakePermissionError(f"{caller} lacks {ptype} permission on {doctype}")
		return allowed

	def get_doc(self, doctype_or_dict: object, doc_name: str | None = None) -> TrialRecord:
		if not isinstance(doctype_or_dict, str) or doc_name is None:
			raise FakeValidationError("Read-only trial site accepts only existing document lookups.")
		stored = self.tables.get(doctype_or_dict, {}).get(doc_name)
		if stored is None:
			raise FakeDoesNotExistError(f"{doctype_or_dict} {doc_name} not found")
		copied = copy.deepcopy(stored)
		if doctype_or_dict == "Report":
			return TrialReportRecord(self, copied)
		return TrialRecord(self, copied)

	def get_list(
		self,
		doctype: str,
		filters: dict | None = None,
		fields: list[str] | None = None,
		order_by: str | None = None,
		limit_page_length: int = 20,
		or_filters: dict | None = None,
	) -> list[dict]:
		self.has_permission(doctype, "read", throw=True)
		active_filters = filters or {}
		matched_rows: list[dict] = []
		for stored in self.tables.get(doctype, {}).values():
			if not self.has_permission(doctype, "read", doc=stored, throw=False):
				continue
			if not _matches_filters(stored, active_filters):
				continue
			if or_filters and not any(_matches_filters(stored, {key: or_filters[key]}) for key in or_filters):
				continue
			if fields:
				matched_rows.append({field_name: copy.deepcopy(stored.get(field_name)) for field_name in fields})
			else:
				matched_rows.append({"name": stored["name"]})
		matched_rows.sort(
			key=lambda row: (str(row.get("posting_date") or ""), str(row.get("name") or "")),
			reverse=bool(order_by and "desc" in order_by.lower()),
		)
		return matched_rows[: int(limit_page_length)]

	def run_erpnext_report(
		self,
		report_name: str,
		filters: dict | None = None,
		ignore_prepared_report: bool = False,
	) -> dict:
		"""Stand-in for ERPNext 16 `Accounts Receivable Summary` and `Accounts Payable Summary`."""
		active_filters = dict(filters or {})
		self.report_calls.append((report_name, copy.deepcopy(active_filters)))
		if report_name in self.denied_gate_reports:
			raise FakePermissionError("GuardedReport refused the report.")
		report_doc = self.get_doc("Report", report_name)
		if not report_doc.is_permitted():
			raise FakePermissionError("Report role check refused the report.")
		self.has_permission(report_doc.ref_doctype, "report", throw=True)

		is_receivable = report_name == "Accounts Receivable Summary"
		invoice_doctype = "Sales Invoice" if is_receivable else "Purchase Invoice"
		party_doctype = "Customer" if is_receivable else "Supplier"
		party_field = "customer" if is_receivable else "supplier"
		return_column = "credit_note" if is_receivable else "debit_note"
		requested_company = active_filters.get("company")
		report_cutoff = str(active_filters.get("report_date") or "9999-12-31")
		party_filter = active_filters.get("party") or []
		selected_parties = (
			set(party_filter) if isinstance(party_filter, list | tuple | set) else {str(party_filter)}
		)

		columns = [
			{"fieldname": "party_type", "fieldtype": "Data"},
			{"fieldname": "party", "fieldtype": "Dynamic Link"},
			{"fieldname": "advance", "fieldtype": "Currency"},
			{"fieldname": "invoiced", "fieldtype": "Currency"},
			{"fieldname": "paid", "fieldtype": "Currency"},
			{"fieldname": return_column, "fieldtype": "Currency"},
			{"fieldname": "outstanding", "fieldtype": "Currency"},
			{"fieldname": "currency", "fieldtype": "Link", "options": "Currency"},
		]

		grouped: dict[tuple[str, str], dict[str, Decimal]] = {}
		for invoice in self.tables.get(invoice_doctype, {}).values():
			if invoice.get("docstatus") != 1 or invoice.get("company") != requested_company:
				continue
			if str(invoice.get("posting_date")) > report_cutoff:
				continue
			party_name = invoice[party_field]
			if selected_parties and party_name not in selected_parties:
				continue
			currency_code = invoice["currency"]
			bucket = grouped.setdefault(
				(party_name, currency_code),
				{
					"invoiced": Decimal("0.00"),
					"paid": Decimal("0.00"),
					"return_note": Decimal("0.00"),
					"advance": Decimal("0.00"),
					"outstanding": Decimal("0.00"),
				},
			)
			invoiced_dec = Decimal(str(invoice["grand_total"]))
			outstanding_dec = Decimal(str(invoice["outstanding_amount"]))
			bucket["invoiced"] += invoiced_dec
			bucket["paid"] += invoiced_dec - outstanding_dec
			bucket["outstanding"] += outstanding_dec

		rows: list[dict | list] = []
		for (party_name, currency_code), totals in sorted(grouped.items()):
			override = self.report_balance_overrides.get((report_name, party_name))
			outstanding_out = float(Decimal(override)) if override is not None else float(totals["outstanding"])
			rows.append(
				{
					"party_type": party_doctype,
					"party": party_name,
					"advance": float(totals["advance"]),
					"invoiced": float(totals["invoiced"]),
					"paid": float(totals["paid"]),
					return_column: float(totals["return_note"]),
					"outstanding": outstanding_out,
					"currency": currency_code,
				}
			)
		if rows:
			# Frappe `query_report.run` appends a positional total row when `add_total_row = 1`.
			first_row = rows[0]
			rows.append(
				[
					"",
					"Total",
					first_row["advance"],
					first_row["invoiced"],
					first_row["paid"],
					first_row[return_column],
					first_row["outstanding"],
					first_row["currency"],
				]
			)
		return {"columns": columns, "result": rows}

	def bridge_hooks(self) -> dict[str, object]:
		if "erpnext_bridge" not in self.installed_apps:
			return {}
		tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
		return {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}

	def runtime_modules(self) -> dict[str, types.ModuleType]:
		"""Build fake `frappe`, `frappe.desk` and `frappe.desk.query_report` modules for `sys.modules`."""
		runtime = types.ModuleType("frappe")
		runtime.PermissionError = FakePermissionError
		runtime.ValidationError = FakeValidationError
		runtime.DoesNotExistError = FakeDoesNotExistError
		runtime._ = lambda text, context=None: text
		runtime.session = types.SimpleNamespace(user=self.user)
		runtime.local = types.SimpleNamespace(site=self.name, response_headers=self.response_headers)
		runtime.db = TrialDatabase(self)
		runtime.get_installed_apps = lambda: list(self.installed_apps)
		runtime.has_permission = self.has_permission
		runtime.get_doc = self.get_doc
		runtime.get_list = self.get_list

		def throw(message: str, exc: type[Exception] = FakeValidationError):
			raise exc(message)

		def whitelist(*_args, **_kwargs):
			return lambda fn: fn

		def get_attr(dotted_path: str):
			module_name, _dot, attr_name = dotted_path.rpartition(".")
			return getattr(importlib.import_module(module_name), attr_name)

		runtime.throw = throw
		runtime.whitelist = whitelist
		runtime.get_attr = get_attr

		desk_module = types.ModuleType("frappe.desk")
		query_report_module = types.ModuleType("frappe.desk.query_report")
		query_report_module.run = self.run_erpnext_report
		desk_module.query_report = query_report_module
		runtime.desk = desk_module
		return {
			"frappe": runtime,
			"frappe.desk": desk_module,
			"frappe.desk.query_report": query_report_module,
		}


class AccountingTrialCase(unittest.TestCase):
	"""Base test harness calling `erpnext_bridge` accounting endpoints through `hooks.py`."""

	def call_bridge(self, site: AccountingTrialSite, action: str, **params) -> dict:
		modules = site.runtime_modules()
		with patch.dict(sys.modules, modules):
			actions = site.bridge_hooks().get("app_module_actions", {})
			self.assertIn(action, actions)
			target_path = actions[action]
			module_name, _dot, fn_name = target_path.rpartition(".")
			api_module = importlib.import_module(module_name)
			importlib.reload(api_module)
			endpoint = getattr(api_module, fn_name)
			return endpoint(**params)


class PartyAccountSummaryAcceptanceTest(AccountingTrialCase):
	"""CC-P384-A: partially paid customer and supplier current accounts match ERPNext reports."""

	def test_cc_p384_a_partially_paid_customer_account_matches_erpnext_report(self):
		site = AccountingTrialSite()
		ledger_before = copy.deepcopy(
			{
				"GL Entry": site.tables["GL Entry"],
				"Payment Ledger Entry": site.tables["Payment Ledger Entry"],
				"Sales Invoice": site.tables["Sales Invoice"],
				"Payment Entry": site.tables["Payment Entry"],
			}
		)

		erpnext_report = site.run_erpnext_report(
			"Accounts Receivable Summary",
			filters={
				"company": COMPANY_ALPHA,
				"report_date": "2026-12-31",
				"party_type": "Customer",
				"party": [CUSTOMER_ALPHA],
				"in_party_currency": 1,
			},
		)
		erpnext_customer_row = next(
			row
			for row in erpnext_report["result"]
			if isinstance(row, dict) and row.get("party") == CUSTOMER_ALPHA
		)
		expected_remaining = f"{Decimal(str(erpnext_customer_row['outstanding'])):.2f}"
		site.report_calls.clear()

		summary = self.call_bridge(
			site,
			"get_party_account_summary",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)

		self.assertEqual(summary["company"], COMPANY_ALPHA)
		self.assertEqual(summary["party_kind"], "customer")
		self.assertEqual(summary["party"], CUSTOMER_ALPHA)
		self.assertEqual(summary["report_name"], "Accounts Receivable Summary")
		self.assertEqual(summary["currency"], "TRY")
		self.assertEqual(summary["period"], {"from_date": "2026-12-01", "to_date": "2026-12-31"})
		self.assertEqual(summary["invoiced_amount"], "2500.00")
		self.assertEqual(summary["paid_amount"], "900.00")
		self.assertEqual(summary["outstanding_amount"], expected_remaining)
		self.assertEqual(summary["outstanding_amount"], "1600.00")
		self.assertEqual(len(site.report_calls), 1)
		self.assertEqual(site.response_headers.get("Cache-Control"), "private, no-store")

		# Prove the bridge never computes `invoiced - paid` on its own: ERPNext report output wins verbatim.
		site.report_balance_overrides[("Accounts Receivable Summary", CUSTOMER_ALPHA)] = "1575.40"
		adjusted = self.call_bridge(
			site,
			"get_party_account_summary",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)
		self.assertEqual(adjusted["outstanding_amount"], "1575.40")

		self.assertEqual(
			{
				"GL Entry": site.tables["GL Entry"],
				"Payment Ledger Entry": site.tables["Payment Ledger Entry"],
				"Sales Invoice": site.tables["Sales Invoice"],
				"Payment Entry": site.tables["Payment Entry"],
			},
			ledger_before,
		)

	def test_supplier_payable_summary_and_company_invoices_and_payments(self):
		site = AccountingTrialSite()

		supplier_summary = self.call_bridge(
			site,
			"get_party_account_summary",
			company=COMPANY_ALPHA,
			party_kind="supplier",
			party=SUPPLIER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)
		self.assertEqual(supplier_summary["report_name"], "Accounts Payable Summary")
		self.assertEqual(supplier_summary["balance_direction"], "payable")
		self.assertEqual(supplier_summary["currency"], "TRY")
		self.assertEqual(supplier_summary["period"], {"from_date": "2026-12-01", "to_date": "2026-12-31"})
		self.assertEqual(supplier_summary["invoiced_amount"], "1800.00")
		self.assertEqual(supplier_summary["paid_amount"], "700.00")
		self.assertEqual(supplier_summary["outstanding_amount"], "1100.00")

		invoice_reply = self.call_bridge(
			site,
			"list_invoices",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)
		self.assertEqual(invoice_reply["currency"], "TRY")
		self.assertEqual(invoice_reply["period"], {"from_date": "2026-12-01", "to_date": "2026-12-31"})
		self.assertEqual(len(invoice_reply["invoices"]), 1)
		first_invoice = invoice_reply["invoices"][0]
		self.assertEqual(first_invoice["name"], SALES_INVOICE_ALPHA)
		self.assertEqual(first_invoice["grand_total"], "2500.00")
		self.assertEqual(first_invoice["outstanding_amount"], "1600.00")
		self.assertEqual(first_invoice["status"], "Partly Paid")

		payment_reply = self.call_bridge(
			site,
			"list_payments",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)
		self.assertEqual(payment_reply["currency"], "TRY")
		self.assertEqual(payment_reply["period"], {"from_date": "2026-12-01", "to_date": "2026-12-31"})
		self.assertEqual(len(payment_reply["payments"]), 1)
		first_payment = payment_reply["payments"][0]
		self.assertEqual(first_payment["name"], CUSTOMER_PAYMENT_ALPHA)
		self.assertEqual(first_payment["paid_amount"], "900.00")
		self.assertEqual(first_payment["references"][0]["reference_name"], SALES_INVOICE_ALPHA)
		self.assertEqual(first_payment["references"][0]["allocated_amount"], "900.00")

	def test_every_amount_names_its_own_currency(self):
		"""ERPNext keeps an invoice balance in the party account currency, and a payment in two currencies."""
		site = AccountingTrialSite()
		invoice = site.tables["Sales Invoice"][SALES_INVOICE_ALPHA]
		invoice.update(currency="USD", party_account_currency="TRY", grand_total=60.0)
		payment = site.tables["Payment Entry"][CUSTOMER_PAYMENT_ALPHA]
		payment.update(paid_to_account_currency="USD", received_amount=20.0)
		query = {
			"company": COMPANY_ALPHA,
			"party_kind": "customer",
			"from_date": "2026-12-01",
			"to_date": "2026-12-31",
		}

		row = self.call_bridge(site, "list_invoices", **query)["invoices"][0]
		self.assertEqual((row["grand_total"], row["currency"]), ("60.00", "USD"))
		self.assertEqual((row["outstanding_amount"], row["outstanding_currency"]), ("1600.00", "TRY"))

		row = self.call_bridge(site, "list_payments", **query)["payments"][0]
		self.assertEqual((row["paid_amount"], row["paid_currency"]), ("900.00", "TRY"))
		self.assertEqual((row["received_amount"], row["received_currency"]), ("20.00", "USD"))
		# The party account of a "Receive" payment is `paid_from`. Unallocated and allocated amounts follow it.
		self.assertEqual(row["currency"], "TRY")

	def test_currency_filter_finds_an_older_payment_behind_newer_ones(self):
		site = AccountingTrialSite()
		payments = site.tables["Payment Entry"]
		older = copy.deepcopy(payments[CUSTOMER_PAYMENT_ALPHA])
		older.update(
			name="ACC-PAY-2026-00090",
			posting_date="2026-12-02",
			paid_from_account_currency="USD",
			paid_to_account_currency="USD",
		)
		payments[older["name"]] = older
		reply = self.call_bridge(
			site,
			"list_payments",
			company=COMPANY_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
			currency="USD",
			limit=1,
		)
		self.assertEqual([row["name"] for row in reply["payments"]], ["ACC-PAY-2026-00090"])

	def test_summary_names_the_day_of_the_balance(self):
		"""The built-in summary reports are balances on one day. `from_date` does not limit the amounts."""
		site = AccountingTrialSite()
		summary = self.call_bridge(
			site,
			"get_party_account_summary",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)
		self.assertEqual(summary["as_of"], "2026-12-31")


class UnauthorizedAccountAccessAcceptanceTest(AccountingTrialCase):
	"""CC-P384-B: unauthorized callers are refused with 403 and never see any amount."""

	def assert_denied_without_leaking_amounts(
		self, site: AccountingTrialSite, caller: str, action: str, **params
	) -> None:
		site.user = caller
		before_tables = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			self.call_bridge(site, action, **params)
		self.assertEqual(refusal.exception.http_status_code, 403)
		error_text = str(refusal.exception)
		for amount_token in SENSITIVE_AMOUNTS:
			self.assertNotIn(amount_token, error_text)
		self.assertEqual(site.tables, before_tables)

	def test_cc_p384_b_unauthorized_user_is_refused_and_sees_no_amount(self):
		for caller in ("Guest", STAFF_NO_FINANCE, ACCOUNTANT_BETA):
			with self.subTest(caller=caller):
				site = AccountingTrialSite()
				self.assert_denied_without_leaking_amounts(
					site,
					caller,
					"get_party_account_summary",
					company=COMPANY_ALPHA,
					party_kind="customer",
					party=CUSTOMER_ALPHA,
					from_date="2026-12-01",
					to_date="2026-12-31",
				)
				self.assertEqual(site.report_calls, [])
				self.assert_denied_without_leaking_amounts(
					site,
					caller,
					"list_invoices",
					company=COMPANY_ALPHA,
					party_kind="customer",
					party=CUSTOMER_ALPHA,
				)
				self.assert_denied_without_leaking_amounts(
					site,
					caller,
					"list_payments",
					company=COMPANY_ALPHA,
					party_kind="customer",
					party=CUSTOMER_ALPHA,
				)

		# Report gate refusal (GuardedReport / Access Rules) also returns 403 with zero amount leakage.
		gated_site = AccountingTrialSite()
		gated_site.denied_gate_reports.add("Accounts Receivable Summary")
		self.assert_denied_without_leaking_amounts(
			gated_site,
			ACCOUNTANT_ALPHA,
			"get_party_account_summary",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)


class AccountingArchitectureAndAiContractTest(AccountingTrialCase):
	"""Verify OOP constructor injection, AI read tools, non-ERPNext 503 and model-less GenUI schema."""

	def test_ai_read_tools_enforce_permissions_and_send_no_data_when_denied(self):
		site = AccountingTrialSite()
		fake_pydantic = types.ModuleType("pydantic")
		fake_pydantic.BaseModel = object
		fake_pydantic.ConfigDict = lambda **kwargs: dict(kwargs)
		fake_pydantic.Field = lambda **kwargs: dict(kwargs)

		hooks_tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
		assigned = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in hooks_tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}
		self.assertIn("erpnext_bridge.accounting_ai_tools.declarations", assigned["ai_tools"])
		for method_path in (
			"erpnext_bridge.api.accounting.get_party_account_summary",
			"erpnext_bridge.api.accounting.list_invoices",
			"erpnext_bridge.api.accounting.list_payments",
		):
			self.assertIn(method_path, assigned["website_user_allowed_methods"])

		modules = {**site.runtime_modules(), "pydantic": fake_pydantic}
		with patch.dict(sys.modules, modules):
			accounting_tools = importlib.import_module("erpnext_bridge.accounting_ai_tools")
			importlib.reload(accounting_tools)
			declared = accounting_tools.declarations()
			self.assertEqual(
				{entry["name"] for entry in declared},
				{"get_party_account_summary", "list_party_invoices", "list_party_payments"},
			)
			for entry in declared:
				self.assertEqual(entry["kind"], "read")

			authorized_summary = accounting_tools.read_party_account_summary(
				company=COMPANY_ALPHA,
				party_kind="customer",
				party=CUSTOMER_ALPHA,
				from_date="2026-12-01",
				to_date="2026-12-31",
			)
			self.assertEqual(authorized_summary["outstanding_amount"], "1600.00")

			site.user = ACCOUNTANT_BETA
			modules["frappe"].session.user = ACCOUNTANT_BETA
			site.report_calls.clear()
			with self.assertRaises(FakePermissionError) as denied:
				accounting_tools.read_party_account_summary(
					company=COMPANY_ALPHA,
					party_kind="customer",
					party=CUSTOMER_ALPHA,
					from_date="2026-12-01",
					to_date="2026-12-31",
				)
			for amount_token in SENSITIVE_AMOUNTS:
				self.assertNotIn(amount_token, str(denied.exception))
			self.assertEqual(site.report_calls, [])

	def test_constructor_injection_missing_erpnext_and_modelless_genui_fallback(self):
		from platform_core.sdk import genui
		from platform_core.sdk.business_documents import (
			BusinessBackendUnavailableError,
			BusinessDocumentRequestError,
		)

		site = AccountingTrialSite()
		custom_calls: list[tuple[str, dict]] = []

		class CustomReportRunner:
			def run(self, report_name: str, filters: dict) -> dict:
				custom_calls.append((report_name, dict(filters)))
				return {
					"columns": [
						{"fieldname": "party"},
						{"fieldname": "invoiced"},
						{"fieldname": "paid"},
						{"fieldname": "credit_note"},
						{"fieldname": "advance"},
						{"fieldname": "outstanding"},
						{"fieldname": "currency"},
					],
					"result": [
						{
							"party": CUSTOMER_ALPHA,
							"invoiced": "3000.00",
							"paid": "1250.00",
							"credit_note": "0.00",
							"advance": "0.00",
							"outstanding": "1750.00",
							"currency": "EUR",
						}
					],
				}

		with patch.dict(sys.modules, site.runtime_modules()):
			accounting_mod = importlib.import_module("erpnext_bridge.accounting")
			service = accounting_mod.ErpnextAccountingService(
				frappe_module=sys.modules["frappe"],
				report_runner=CustomReportRunner(),
			)
			injected_summary = service.get_party_account_summary(
				company=COMPANY_ALPHA,
				party_kind="customer",
				party=CUSTOMER_ALPHA,
				from_date="2026-12-01",
				to_date="2026-12-31",
			)
			self.assertEqual(injected_summary["currency"], "EUR")
			self.assertEqual(injected_summary["outstanding_amount"], "1750.00")
			self.assertEqual(len(custom_calls), 1)

			with self.assertRaises(BusinessDocumentRequestError):
				service.get_party_account_summary(
					company=COMPANY_ALPHA,
					party_kind="customer",
					party=CUSTOMER_ALPHA,
					from_date="2026-12-31",
					to_date="2026-12-01",
				)

			site.installed_apps.remove("erpnext")
			with self.assertRaises(BusinessBackendUnavailableError) as missing_backend:
				service.get_party_account_summary(
					company=COMPANY_ALPHA,
					party_kind="customer",
					party=CUSTOMER_ALPHA,
				)
			self.assertEqual(missing_backend.exception.http_status_code, 503)

		# When no model is configured, GenUI returns the validated base field schema without calling a model.
		schema_service = genui.genui_schema_service(
			schema_reader=lambda _doc: [
				{"field": "company", "editable": False, "mode": "manual"},
				{"field": "party", "editable": False, "mode": "manual"},
				{"field": "outstanding_amount", "editable": False, "mode": "manual"},
			]
		)
		base_controls = schema_service.components({"doctype": "Sales Invoice"}, None)
		self.assertEqual(
			[control["field"] for control in base_controls],
			["company", "party", "outstanding_amount"],
		)
		self.assertTrue(all(control["type"] == "field" for control in base_controls))


if __name__ == "__main__":
	unittest.main()
