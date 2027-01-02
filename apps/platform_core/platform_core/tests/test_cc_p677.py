# SPDX-License-Identifier: MIT
"""CC-P677 (Utopia HYB-ORG02): report permitted group companies with ERPNext consolidation."""

from __future__ import annotations

import ast
import copy
import importlib
import json
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
CORE_APP, BRIDGE_APP = REPO / "apps" / "platform_core", REPO / "apps" / "erpnext_bridge"
for app_path in (CORE_APP, BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

TENANT_A, TENANT_B = "org02-a.localhost", "org02-b.localhost"
GROUP_HOLDING = "Org02 Holding Ltd"
SUB_ENERGY, SUB_LOGISTICS = "Org02 Energy Ltd", "Org02 Logistics Ltd"
SUB_RESTRICTED = "Org02 Restricted Capital Ltd"
FOREIGN_GROUP = "Org02 Foreign Group Ltd"
GROUP_USER = "group.accountant@org02.example.test"
PARTIAL_USER = "partial.accountant@org02.example.test"
PARENT_ONLY_USER = "parent.only@org02.example.test"
SALES_ONLY_USER = "sales.viewer@org02.example.test"
FOREIGN_USER = "foreign.accountant@org02.example.test"
PERMITTED_ROLE, UNPERMITTED_ROLE = "Accounts Manager", "Sales User"
GPL_V3 = "GNU General Public License (v3)"
RESTRICTED_TOKENS = (SUB_RESTRICTED, "9100", "4100", "5000", "11100", "6200")


class _FrappeProxy(types.ModuleType):
	def __init__(self, target: SimpleNamespace):
		super().__init__("frappe")
		self._target = target

	def __getattr__(self, attr_name: str):
		return getattr(self._target, attr_name)


class FakePermissionError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeDoesNotExistError(Exception):
	http_status_code = 404


class TrialRecord:
	"""In-memory Frappe Document stand-in without dictionary indexing."""

	def __init__(self, fields: dict):
		self._fields = copy.deepcopy(fields)

	def get(self, key: str, default: object = None) -> object:
		return self._fields.get(key, default)

	def __getattr__(self, key: str):
		if key.startswith("_") or key not in self._fields:
			raise AttributeError(key)
		return self._fields[key]


class TrialReportRecord(TrialRecord):
	def __init__(self, site: Org02TrialSite, fields: dict):
		super().__init__(fields)
		self._site = site

	def is_permitted(self) -> bool:
		return bool(self._site.user_roles.get(self._site.user, set()) & set(self.get("roles", ())))


class FakeConsolidationPort:
	"""In-memory domain port stand-in verifying pure domain consolidation rules."""

	def __init__(self, slice_reply):
		self.slice_reply = slice_reply
		self.queries = []

	def fetch_slice(self, query):
		self.queries.append(query)
		return self.slice_reply


def _matches_condition(stored: object, condition: object) -> bool:
	if isinstance(condition, list | tuple) and len(condition) == 2:
		sign, bound = condition
		if sign == ">=":
			return stored is not None and stored >= bound
		if sign == "<=":
			return stored is not None and stored <= bound
	return stored == condition


class Org02TrialSite:
	"""Isolated org02 tenant stand-in reproducing ERPNext 16.64.1 Consolidated Financial Statement."""

	def __init__(
		self,
		site_name: str = TENANT_A,
		*,
		with_restricted_subsidiary: bool = False,
		period_factor: int = 1,
		site_environment: str = "trial",
		versions: dict[str, str] | None = None,
		licenses: dict[str, str] | None = None,
		extra_conf: dict[str, object] | None = None,
	):
		self.name = site_name
		self.installed_apps = ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		self.versions = {"frappe": "16.68.0", "erpnext": "16.64.1", **(versions or {})}
		self.licenses = {
			"frappe": "MIT",
			"platform_core": "MIT",
			"erpnext_bridge": "MIT",
			"erpnext": GPL_V3,
			**(licenses or {}),
		}
		self.conf: dict[str, object] = {"site_environment": site_environment, **(extra_conf or {})}
		self.user = GROUP_USER
		self.response_headers: dict[str, str] = {}
		self.report_calls: list[tuple[str, dict]] = []
		self.share_only_doctypes: set[tuple[str, str]] = set()
		group_rgt = 8 if with_restricted_subsidiary else 6
		companies = {
			GROUP_HOLDING: {
				"doctype": "Company", "name": GROUP_HOLDING, "is_group": 1, "parent_company": None,
				"lft": 1, "rgt": group_rgt, "default_currency": "TRY",
			},
			SUB_ENERGY: {
				"doctype": "Company", "name": SUB_ENERGY, "is_group": 0, "parent_company": GROUP_HOLDING,
				"lft": 2, "rgt": 3, "default_currency": "TRY",
			},
			SUB_LOGISTICS: {
				"doctype": "Company", "name": SUB_LOGISTICS, "is_group": 0, "parent_company": GROUP_HOLDING,
				"lft": 4, "rgt": 5, "default_currency": "TRY",
			},
			FOREIGN_GROUP: {
				"doctype": "Company", "name": FOREIGN_GROUP, "is_group": 1, "parent_company": None,
				"lft": 9, "rgt": 10, "default_currency": "TRY",
			},
		}
		if with_restricted_subsidiary:
			companies[SUB_RESTRICTED] = {
				"doctype": "Company", "name": SUB_RESTRICTED, "is_group": 0, "parent_company": GROUP_HOLDING,
				"lft": 6, "rgt": 7, "default_currency": "TRY",
			}
		self.tables: dict[str, dict[str, dict]] = {
			"Company": companies,
			"Fiscal Year": {
				"2026": {"doctype": "Fiscal Year", "name": "2026", "year_start_date": "2026-01-01", "year_end_date": "2026-12-31"},
			},
			"GL Entry": {
				"GLE-0001": {"doctype": "GL Entry", "name": "GLE-0001", "company": SUB_ENERGY, "credit": 1200 * period_factor},
			},
			"Report": {
				"Consolidated Financial Statement": {
					"doctype": "Report",
					"name": "Consolidated Financial Statement",
					"ref_doctype": "Account",
					"report_type": "Script Report",
					"roles": ("Accounts User", "Auditor", PERMITTED_ROLE),
				},
			},
		}
		self.period_factor = period_factor
		self.user_roles = {
			GROUP_USER: {PERMITTED_ROLE},
			PARTIAL_USER: {PERMITTED_ROLE},
			PARENT_ONLY_USER: {PERMITTED_ROLE},
			FOREIGN_USER: {PERMITTED_ROLE},
			SALES_ONLY_USER: {UNPERMITTED_ROLE},
			"Guest": set(),
		}
		finance_rights = {"Company": {"read"}, "Account": {"read", "report"}, "GL Entry": {"read"}, "Fiscal Year": {"read"}}
		self.permissions = {
			GROUP_USER: copy.deepcopy(finance_rights),
			PARTIAL_USER: copy.deepcopy(finance_rights),
			PARENT_ONLY_USER: copy.deepcopy(finance_rights),
			FOREIGN_USER: copy.deepcopy(finance_rights),
			SALES_ONLY_USER: {"Company": {"read"}},
			"Guest": {},
		}
		all_group = {GROUP_HOLDING, SUB_ENERGY, SUB_LOGISTICS} | ({SUB_RESTRICTED} if with_restricted_subsidiary else set())
		self.allowed_companies = {
			GROUP_USER: all_group,
			PARTIAL_USER: {GROUP_HOLDING, SUB_ENERGY, SUB_LOGISTICS},
			PARENT_ONLY_USER: {GROUP_HOLDING},
			SALES_ONLY_USER: {GROUP_HOLDING, SUB_ENERGY, SUB_LOGISTICS},
			FOREIGN_USER: {FOREIGN_GROUP},
			"Guest": set(),
		}

	def has_permission(self, doctype: str, ptype: str = "read", doc: object = None, user: str | None = None, throw: bool = False, ignore_share_permissions: bool = False) -> bool:
		caller = user or self.user
		if ignore_share_permissions and (caller, doctype) in self.share_only_doctypes:
			allowed = False
		else:
			allowed = ptype in self.permissions.get(caller, {}).get(doctype, set())
		if allowed and doc is not None and doctype == "Company":
			company_name = doc if isinstance(doc, str) else doc.get("name")
			allowed = company_name in self.allowed_companies.get(caller, set())
		if not allowed and throw:
			raise FakePermissionError(f"{caller} lacks {ptype} on {doctype}")
		return allowed

	def get_doc(self, doctype: str, doc_name: str):
		stored = self.tables.get(doctype, {}).get(doc_name)
		if stored is None:
			raise FakeDoesNotExistError(doc_name)
		return TrialReportRecord(self, stored) if doctype == "Report" else TrialRecord(stored)

	def get_list(self, doctype: str, filters: dict | None = None, fields: list[str] | None = None, order_by: str | None = None, limit_page_length: int = 20) -> list[dict]:
		self.has_permission(doctype, "read", throw=True)
		active = filters or {}
		rows = [
			{field: stored.get(field) for field in (fields or ["name"])}
			for stored in self.tables.get(doctype, {}).values()
			if self.has_permission(doctype, "read", doc=stored, throw=False)
			and all(_matches_condition(stored.get(field), cond) for field, cond in active.items())
		]
		rows.sort(key=lambda row: (row.get("lft") or 0, str(row.get("name") or "")))
		return rows[: int(limit_page_length)]

	def run_erpnext_report(self, report_name: str, filters: dict | None = None, ignore_prepared_report: bool = False) -> dict:
		"""Mimic upstream ERPNext 16.64.1 Consolidated Financial Statement, including raw SQL tree expansion."""
		active = dict(filters or {})
		self.report_calls.append((report_name, copy.deepcopy(active)))
		root = self.tables["Company"][active["company"]]
		tree_companies = [
			row["name"]
			for row in sorted(self.tables["Company"].values(), key=lambda company_row: company_row["lft"])
			if root["lft"] <= row["lft"] and row["rgt"] <= root["rgt"]
		]
		is_second_quarter = str(active.get("period_start_date", "")).startswith("2026-04")
		scale = self.period_factor
		own_income = {
			GROUP_HOLDING: 0.0,
			SUB_ENERGY: (1500.0 if is_second_quarter else 1200.0) * scale,
			SUB_LOGISTICS: (1100.0 if is_second_quarter else 800.0) * scale,
			SUB_RESTRICTED: 9100.0 * scale,
			FOREIGN_GROUP: 300.0 * scale,
		}
		own_expense = {
			GROUP_HOLDING: 0.0,
			SUB_ENERGY: (600.0 if is_second_quarter else 500.0) * scale,
			SUB_LOGISTICS: (400.0 if is_second_quarter else 300.0) * scale,
			SUB_RESTRICTED: 4100.0 * scale,
			FOREIGN_GROUP: 100.0 * scale,
		}
		accumulated = bool(active.get("accumulated_in_group_company"))
		currency = active.get("presentation_currency") or root["default_currency"]
		columns = [
			{"fieldname": "account", "label": "Account", "fieldtype": "Link", "options": "Account"},
			{"fieldname": "currency", "label": "Currency", "fieldtype": "Link", "options": "Currency"},
			*[
				{"fieldname": name, "label": f"{name} ({currency})", "fieldtype": "Currency", "company_name": name}
				for name in tree_companies
			],
		]

		def build_row(account_label: str, amounts_by_company: dict[str, float], root_type: str | None = None) -> dict:
			row_amounts = {name: amounts_by_company.get(name, 0.0) for name in tree_companies}
			if accumulated:
				row_amounts[root["name"]] = sum(row_amounts.values())
			raw_total = row_amounts[root["name"]] if accumulated else sum(row_amounts.values())
			built = {"account": account_label, "account_name": account_label, "currency": currency, **row_amounts, "total": raw_total}
			if root_type:
				built["root_type"] = root_type
			return built

		profit_map = {name: own_income.get(name, 0.0) - own_expense.get(name, 0.0) for name in tree_companies}
		income_row = build_row("400 - Sales", own_income, "Income")
		total_income = build_row("'Total Income (Credit)'", own_income)
		expense_row = build_row("500 - Operating Expense", own_expense, "Expense")
		total_expense = build_row("'Total Expense (Debit)'", own_expense)
		profit_row = build_row("'Profit for the year'", profit_map)
		return {
			"columns": columns,
			"result": [income_row, total_income, {}, expense_row, total_expense, {}, profit_row],
			"report_summary": [
				{"label": "Total Income", "value": total_income["total"], "currency": currency},
				{"label": "Total Expense", "value": total_expense["total"], "currency": currency},
				{"label": "Net Profit", "value": profit_row["total"], "currency": currency},
			],
		}

	def build_frappe_modules(self) -> dict[str, types.ModuleType]:
		def read_hooks(hook_name: str, app_name: str | None = None):
			if hook_name == "app_license" and app_name in self.licenses:
				return [self.licenses[app_name]]
			if app_name == "erpnext_bridge":
				declared = getattr(importlib.import_module("erpnext_bridge.hooks"), hook_name, None)
				return [] if declared is None else (declared if isinstance(declared, list) else [declared])
			return []

		def get_attr(dotted_path: str):
			app_prefix, _dot, attr_name = dotted_path.partition(".")
			if app_prefix not in self.installed_apps:
				raise ImportError(app_prefix)
			if attr_name == "__version__":
				return self.versions[app_prefix]
			mod_name, _sep, target = dotted_path.rpartition(".")
			return getattr(importlib.import_module(mod_name), target)

		def throw(message: str, exc: type[Exception] | None = None):
			raise (exc or FakeValidationError)(message)

		desk_mod = types.ModuleType("frappe.desk")
		report_mod = types.ModuleType("frappe.desk.query_report")
		report_mod.run = self.run_erpnext_report
		desk_mod.query_report = report_mod
		target_ns = SimpleNamespace(
			__version__=self.versions["frappe"],
			conf=self.conf,
			flags=SimpleNamespace(in_test=False),
			PermissionError=FakePermissionError,
			ValidationError=FakeValidationError,
			DoesNotExistError=FakeDoesNotExistError,
			session=SimpleNamespace(user=self.user),
			local=SimpleNamespace(site=self.name, conf=self.conf, response_headers=self.response_headers),
			get_installed_apps=lambda **_kw: list(self.installed_apps),
			has_permission=self.has_permission,
			get_doc=self.get_doc,
			get_list=self.get_list,
			db=SimpleNamespace(exists=lambda doctype, name: doctype == "DocType" or name in self.tables.get(doctype, {})),
			get_hooks=read_hooks,
			get_attr=get_attr,
			throw=throw,
			whitelist=lambda **_kw: (lambda fn: fn),
			desk=desk_mod,
		)
		vars(target_ns)["_"] = lambda message, context=None: message
		frappe_mod = _FrappeProxy(target_ns)
		return {"frappe": frappe_mod, "frappe.desk": desk_mod, "frappe.desk.query_report": report_mod}


class ConsolidationTrialCase(unittest.TestCase):
	"""Base test harness invoking consolidation through `erpnext_bridge/hooks.py`."""

	def call_consolidation(self, site: Org02TrialSite, **params) -> dict:
		hooks = importlib.import_module("erpnext_bridge.hooks")
		dotted_target = hooks.app_module_actions["get_consolidated_financial_statement"]
		module_path, _dot, func_name = dotted_target.rpartition(".")
		with patch.dict(sys.modules, site.build_frappe_modules()):
			sys.modules.pop(module_path, None)
			endpoint_module = importlib.import_module(module_path)
			return getattr(endpoint_module, func_name)(**params)


class TestGroupConsolidation(ConsolidationTrialCase):
	"""Verify domain port, org02 trial profile, permitted multi-period totals and partial-access boundary."""

	def test_cc_p677_domain_port_with_fake_provider_and_pure_ast(self):
		from erpnext_bridge import consolidation_domain as domain

		tree = ast.parse(Path(domain.__file__).read_text(encoding="utf-8"))
		imported = {
			alias.name.split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.Import)
			for alias in node.names
		} | {
			(node.module or "").split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.ImportFrom)
		}
		self.assertLessEqual(imported, {"__future__", "collections", "dataclasses", "datetime", "decimal", "re", "typing"})
		names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(names & {"frappe", "sql", "requests", "socket", "urllib", "model_gateway"})

		query = domain.ConsolidationQuery.from_inputs(
			company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
		)
		full_port = FakeConsolidationPort(
			domain.RawConsolidationSlice(
				company=GROUP_HOLDING,
				statement="Profit and Loss Statement",
				currency="TRY",
				period_start="2026-01-01",
				period_end="2026-03-31",
				permitted_companies=(GROUP_HOLDING, SUB_ENERGY, SUB_LOGISTICS),
				omitted_company_count=0,
				rows=({"account": "400 - Sales", "amounts": {GROUP_HOLDING: "0", SUB_ENERGY: Decimal("1200.5"), SUB_LOGISTICS: "799.50"}},),
			)
		)
		full_reply = domain.consolidate_permitted_group(query, full_port)
		self.assertTrue(full_reply["complete_group"])
		self.assertEqual(full_reply["coverage"], "complete_group")
		self.assertEqual(full_reply["rows"][0]["permitted_total"], "2000.00")
		self.assertEqual(full_reply["rows"][0]["group_total"], "2000.00")

		partial_port = FakeConsolidationPort(
			domain.RawConsolidationSlice(
				company=GROUP_HOLDING,
				statement="Profit and Loss Statement",
				currency="TRY",
				period_start="2026-01-01",
				period_end="2026-03-31",
				permitted_companies=(GROUP_HOLDING, SUB_ENERGY),
				omitted_company_count=1,
				rows=({"account": "400 - Sales", "amounts": {GROUP_HOLDING: "0", SUB_ENERGY: "1200.00", SUB_RESTRICTED: "9100.00"}},),
			)
		)
		partial_reply = domain.consolidate_permitted_group(query, partial_port)
		self.assertFalse(partial_reply["complete_group"])
		self.assertEqual(partial_reply["coverage"], "partial_permitted")
		self.assertEqual(partial_reply["rows"][0]["permitted_total"], "1200.00")
		self.assertIsNone(partial_reply["rows"][0]["group_total"])
		self.assertNotIn(SUB_RESTRICTED, partial_reply["rows"][0]["company_amounts"])

		strict_query = domain.ConsolidationQuery.from_inputs(
			company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31", require_complete_group=True
		)
		with self.assertRaises(domain.ConsolidationPermissionError):
			domain.consolidate_permitted_group(strict_query, partial_port)
		with self.assertRaises(domain.ConsolidationRequestError):
			domain.ConsolidationQuery.from_inputs(company=GROUP_HOLDING, from_date="2026-06-01", to_date="2026-01-01")

	def test_cc_p677_org02_trial_profile_version_range_license_and_no_production(self):
		from erpnext_bridge.consolidation import (
			IncompatibleTrialProfileError,
			ProductionTrialRefusedError,
			verify_org02_trial_profile,
		)

		trial_site = Org02TrialSite()
		with patch.dict(sys.modules, trial_site.build_frappe_modules()):
			checked = verify_org02_trial_profile(ensure_compatible=True, refuse_production=True)
		self.assertTrue(checked["compatible"])
		self.assertEqual((checked["trial"], checked["erpnext_version"], checked["erpnext_license"]), ("org02", "16.64.1", GPL_V3))

		for bad_site in (
			Org02TrialSite(versions={"erpnext": "15.40.0"}),
			Org02TrialSite(versions={"erpnext": "17.0.0"}),
			Org02TrialSite(licenses={"erpnext": "Proprietary"}),
			Org02TrialSite(extra_conf={"closed_app_modules": ["erpnext"]}),
		):
			with patch.dict(sys.modules, bad_site.build_frappe_modules()), self.assertRaises(IncompatibleTrialProfileError):
				verify_org02_trial_profile(ensure_compatible=True)

		for prod_env in ("production", "live", ""):
			prod_site = Org02TrialSite(site_environment=prod_env)
			with patch.dict(sys.modules, prod_site.build_frappe_modules()), self.assertRaises(ProductionTrialRefusedError):
				verify_org02_trial_profile(ensure_compatible=True, refuse_production=True)

	def test_cc_p677_a_two_subsidiaries_across_periods_and_tenant_isolation(self):
		tenant_a = Org02TrialSite(TENANT_A, period_factor=1)
		tenant_b = Org02TrialSite(TENANT_B, period_factor=2)

		q1_reply = self.call_consolidation(
			tenant_a, company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
		)
		q2_reply = self.call_consolidation(
			tenant_a, company=GROUP_HOLDING, from_date="2026-04-01", to_date="2026-06-30"
		)
		tenant_b_q1 = self.call_consolidation(
			tenant_b, company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
		)

		self.assertEqual(tenant_a.report_calls[0][0], "Consolidated Financial Statement")
		self.assertEqual(tenant_a.report_calls[0][1]["accumulated_in_group_company"], 0)
		self.assertEqual(tenant_a.response_headers.get("Cache-Control"), "private, no-store")
		self.assertEqual(q1_reply["permitted_companies"], [GROUP_HOLDING, SUB_ENERGY, SUB_LOGISTICS])
		self.assertTrue(q1_reply["complete_group"])
		self.assertEqual(q1_reply["omitted_company_count"], 0)

		q1_by_account = {row["account"]: row for row in q1_reply["rows"]}
		q2_by_account = {row["account"]: row for row in q2_reply["rows"]}
		b_by_account = {row["account"]: row for row in tenant_b_q1["rows"]}

		self.assertEqual(q1_by_account["400 - Sales"]["permitted_total"], "2000.00")
		self.assertEqual(q1_by_account["400 - Sales"]["group_total"], "2000.00")
		self.assertEqual(q1_by_account["'Profit for the year'"]["permitted_total"], "1200.00")
		self.assertEqual(q1_by_account["'Profit for the year'"]["group_total"], "1200.00")

		self.assertEqual(q2_by_account["400 - Sales"]["permitted_total"], "2600.00")
		self.assertEqual(q2_by_account["400 - Sales"]["group_total"], "2600.00")
		self.assertEqual(q2_by_account["'Profit for the year'"]["permitted_total"], "1600.00")
		self.assertEqual(q2_by_account["'Profit for the year'"]["group_total"], "1600.00")

		self.assertEqual(b_by_account["400 - Sales"]["permitted_total"], "4000.00")
		self.assertEqual(b_by_account["'Profit for the year'"]["group_total"], "2400.00")

	def test_cc_p677_b_inaccessible_subsidiary_excluded_and_no_misleading_group_total(self):
		site = Org02TrialSite(TENANT_A, with_restricted_subsidiary=True)
		site.user = PARTIAL_USER
		before_tables = copy.deepcopy(site.tables)

		partial_reply = self.call_consolidation(
			site, company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
		)
		self.assertFalse(partial_reply["complete_group"])
		self.assertEqual(partial_reply["coverage"], "partial_permitted")
		self.assertEqual(partial_reply["omitted_company_count"], 1)
		self.assertEqual(partial_reply["permitted_companies"], [GROUP_HOLDING, SUB_ENERGY, SUB_LOGISTICS])
		for row in partial_reply["rows"]:
			self.assertIsNone(row["group_total"])
		for summary_row in partial_reply["summary"]:
			self.assertIsNone(summary_row["group_total"])
		by_account = {row["account"]: row for row in partial_reply["rows"]}
		self.assertEqual(by_account["400 - Sales"]["permitted_total"], "2000.00")
		self.assertEqual(by_account["'Profit for the year'"]["permitted_total"], "1200.00")

		serialized = json.dumps(partial_reply)
		for secret_token in RESTRICTED_TOKENS:
			self.assertNotIn(secret_token, serialized)

		with self.assertRaises(FakePermissionError):
			self.call_consolidation(
				site, company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31", require_complete_group=True
			)

		for denied_caller in (PARENT_ONLY_USER, SALES_ONLY_USER, FOREIGN_USER, "Guest"):
			denied_site = Org02TrialSite(TENANT_A, with_restricted_subsidiary=True)
			denied_site.user = denied_caller
			with self.assertRaises(FakePermissionError) as denied:
				self.call_consolidation(
					denied_site, company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
				)
			self.assertEqual(denied.exception.http_status_code, 403)
			self.assertEqual(denied_site.report_calls, [])
			for secret_token in RESTRICTED_TOKENS:
				self.assertNotIn(secret_token, str(denied.exception))

		shared_site = Org02TrialSite(TENANT_A, with_restricted_subsidiary=True)
		shared_site.share_only_doctypes.add((GROUP_USER, "Account"))
		with self.assertRaises(FakePermissionError):
			self.call_consolidation(shared_site, company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31")
		self.assertEqual(shared_site.report_calls, [])
		self.assertEqual(site.tables, before_tables)

	def test_cc_p677_ai_contract_and_model_outage_isolation(self):
		hooks = importlib.import_module("erpnext_bridge.hooks")
		self.assertIn("erpnext_bridge.consolidation_ai_tools.declarations", hooks.ai_tools)
		self.assertIn(
			"erpnext_bridge.api.consolidation.get_consolidated_financial_statement",
			hooks.website_user_allowed_methods,
		)

		fake_pydantic = types.ModuleType("pydantic")
		fake_pydantic.BaseModel = object
		fake_pydantic.ConfigDict = lambda **kwargs: dict(kwargs)
		fake_pydantic.Field = lambda **kwargs: dict(kwargs)

		site = Org02TrialSite(TENANT_A)
		with patch.dict(sys.modules, {**site.build_frappe_modules(), "pydantic": fake_pydantic}):
			sys.modules.pop("erpnext_bridge.consolidation_ai_tools", None)
			ai_module = importlib.import_module("erpnext_bridge.consolidation_ai_tools")
			declared = ai_module.declarations()
			self.assertEqual([entry["name"] for entry in declared], ["get_consolidated_financial_statement"])
			self.assertEqual(declared[0]["kind"], "read")
			self.assertEqual(ai_module.ConsolidatedStatementArguments.model_config["extra"], "forbid")
			tool_reply = ai_module.read_consolidated_financial_statement(
				company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
			)
			self.assertTrue(tool_reply["complete_group"])

		denied_site = Org02TrialSite(TENANT_A)
		denied_site.user = SALES_ONLY_USER
		with patch.dict(sys.modules, {**denied_site.build_frappe_modules(), "pydantic": fake_pydantic}), self.assertRaises(FakePermissionError):
			sys.modules.pop("erpnext_bridge.consolidation_ai_tools", None)
			importlib.import_module("erpnext_bridge.consolidation_ai_tools").read_consolidated_financial_statement(
				company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
			)
		self.assertEqual(denied_site.report_calls, [])

		def raise_model_down(*_args, **_kwargs):
			raise TimeoutError("AI model down")

		broken_gateway = types.ModuleType("platform_core.model_gateway")
		broken_gateway.complete = raise_model_down
		with patch.dict(sys.modules, {"platform_core.model_gateway": broken_gateway}):
			with self.assertRaises(TimeoutError):
				broken_gateway.complete()
			direct_reply = self.call_consolidation(
				Org02TrialSite(TENANT_A), company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31"
			)
		self.assertEqual(direct_reply["rows"][0]["permitted_total"], "2000.00")


if __name__ == "__main__":
	unittest.main()
