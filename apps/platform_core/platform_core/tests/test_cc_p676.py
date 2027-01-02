# SPDX-License-Identifier: MIT
"""CC-P676 (Utopia HYB-ORG01): present the company hierarchy within one tenant with permissions."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
	sys.path.insert(0, str(PACKAGE_ROOT))

from platform_core.sdk import company_hierarchy
from platform_core.sdk.company_hierarchy import (
	CompanyGrant,
	CompanyHierarchyPort,
	CompanyHierarchyService,
	CompanyNode,
	CompanyTreeNode,
	FakeCompanyHierarchyPort,
	FakeOrgTenantStore,
	HierarchyPermissionError,
	TenantBoundaryError,
)
from platform_core.sdk.company_hierarchy_frappe import (
	PERMITTED_ROLE,
	UNPERMITTED_ROLE,
	FrappeCompanyHierarchyAdapter,
	IncompatibleTrialProfileError,
	ProductionTrialRefusedError,
	ensure_org01_trial_roles,
	run_group_report,
	suggest_company_scope,
	tenant_company_hierarchy,
	verify_org01_trial_profile,
)

TENANT_A, TENANT_B = "org01-a.localhost", "org01-b.localhost"
HOLDING, NORTH, SOUTH, WEST = "ORG01 Holding", "ORG01 North", "ORG01 South", "ORG01 West"
BETA_HOLDING, BETA_BRANCH = "ORG01 Beta Holding", "ORG01 Beta Branch"
SALES_REPORT, INVOICE_DOCTYPE = "ORG01 Sales Register", "Sales Invoice"
HOLDING_USER = "group.reader@org01.example.test"
NORTH_USER = "north.reader@org01.example.test"
PARENT_ONLY_USER = "holding.only@org01.example.test"
RESTRICTED_USER = "restricted@org01.example.test"
BETA_USER = "beta.reader@org01.example.test"
GPL_V3 = "GNU General Public License (v3)"

TENANT_A_COMPANIES = (
	CompanyNode(HOLDING, HOLDING, None, True, 1, 6),
	CompanyNode(NORTH, NORTH, HOLDING, False, 2, 3),
	CompanyNode(SOUTH, SOUTH, HOLDING, False, 4, 5),
	CompanyNode(WEST, WEST, None, False, 7, 8),
)
TENANT_B_COMPANIES = (
	CompanyNode(BETA_HOLDING, BETA_HOLDING, None, True, 1, 4),
	CompanyNode(BETA_BRANCH, BETA_BRANCH, BETA_HOLDING, False, 2, 3),
	CompanyNode(NORTH, NORTH, None, False, 5, 6),
)
TENANT_A_ROWS = (
	{"voucher": "SINV-A-01", "company": HOLDING, "amount": "100.00"},
	{"voucher": "SINV-A-02", "company": NORTH, "amount": "250.00"},
	{"voucher": "SINV-A-03", "company": SOUTH, "amount": "400.00"},
	{"voucher": "SINV-A-04", "company": WEST, "amount": "900.00"},
	{"voucher": "TOTAL", "company": None, "amount": "1650.00"},
)
TENANT_B_ROWS = (
	{"voucher": "SINV-B-01", "company": BETA_HOLDING, "amount": "50.00"},
	{"voucher": "SINV-B-02", "company": BETA_BRANCH, "amount": "75.00"},
	{"voucher": "SINV-B-03", "company": NORTH, "amount": "999.00"},
)


class _StandInPermissionError(PermissionError):
	http_status_code = 403


class _StandInValidationError(ValueError):
	http_status_code = 417


class _StandInDoesNotExistError(LookupError):
	http_status_code = 404


def _load_panel_modules():
	loaded = sys.modules.get("frappe")
	if getattr(loaded, "__file__", None) is not None or importlib.util.find_spec("frappe") is not None:
		return importlib.import_module("platform_core.api.reports"), importlib.import_module("platform_core.access.panel_reports")
	passthrough = lambda *_args, **_kw: (lambda fn: fn)
	frappe_stub = types.ModuleType("frappe")
	frappe_stub.__dict__.update(
		whitelist=passthrough,
		_=lambda text, context=None: text,
		PermissionError=_StandInPermissionError,
		ValidationError=_StandInValidationError,
		DoesNotExistError=_StandInDoesNotExistError,
	)
	rate_stub = types.ModuleType("frappe.rate_limiter")
	rate_stub.rate_limit = passthrough
	http_stub = types.ModuleType("platform_core.shell.http")
	http_stub.require_session = None
	api_pkg = types.ModuleType("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE_ROOT / "platform_core" / "api")]
	stubs = {"frappe": frappe_stub, "frappe.rate_limiter": rate_stub, "platform_core.api": api_pkg, "platform_core.shell.http": http_stub}
	with patch.dict(sys.modules, stubs):
		return importlib.import_module("platform_core.api.reports"), importlib.import_module("platform_core.access.panel_reports")


REPORTS_API, PANEL_REPORTS = _load_panel_modules()


class CompanyHierarchyContractChecks:
	"""Shared contract checks executed against both the fake port and the Frappe org01 trial adapter."""

	def service_for(self, tenant_id: str, user: str) -> tuple[CompanyHierarchyService, list]:
		raise NotImplementedError

	def test_cc_p676_a_filters_linked_companies_and_group_report_within_tenant(self) -> None:
		service, report_calls = self.service_for(TENANT_A, HOLDING_USER)
		self.assertIsInstance(service.port, CompanyHierarchyPort)
		hierarchy_view = service.hierarchy(TENANT_A)
		self.assertEqual(hierarchy_view.tenant_id, TENANT_A)
		self.assertEqual(
			hierarchy_view.companies,
			(
				CompanyTreeNode(HOLDING, HOLDING, None, True, (NORTH, SOUTH)),
				CompanyTreeNode(NORTH, NORTH, HOLDING, False, ()),
				CompanyTreeNode(SOUTH, SOUTH, HOLDING, False, ()),
			),
		)

		report_view = service.group_report(TENANT_A, root_company=HOLDING, report_name=SALES_REPORT)
		self.assertEqual(report_view.companies, (HOLDING, NORTH, SOUTH))
		self.assertEqual([row["voucher"] for row in report_view.rows], ["SINV-A-01", "SINV-A-02", "SINV-A-03"])
		self.assertEqual(len(report_calls), 1)

		north_only = service.group_report(TENANT_A, root_company=NORTH, report_name=SALES_REPORT)
		self.assertEqual(north_only.companies, (NORTH,))
		self.assertEqual([row["voucher"] for row in north_only.rows], ["SINV-A-02"])

		parent_only_service, _calls = self.service_for(TENANT_A, PARENT_ONLY_USER)
		self.assertEqual(parent_only_service.hierarchy(TENANT_A).companies, (CompanyTreeNode(HOLDING, HOLDING, None, True, ()),))
		parent_report = parent_only_service.group_report(TENANT_A, root_company=HOLDING, report_name=SALES_REPORT)
		self.assertEqual([row["voucher"] for row in parent_report.rows], ["SINV-A-01"])

	def test_cc_p676_b_blocks_cross_tenant_sibling_escalation_and_unpermitted_role(self) -> None:
		north_service, north_calls = self.service_for(TENANT_A, NORTH_USER)
		self.assertEqual(north_service.hierarchy(TENANT_A).companies, (CompanyTreeNode(NORTH, NORTH, None, False, ()),))

		for forbidden_company in (SOUTH, HOLDING, WEST, BETA_HOLDING):
			with self.assertRaises(HierarchyPermissionError):
				north_service.hierarchy(TENANT_A, root_company=forbidden_company)
			with self.assertRaises(HierarchyPermissionError):
				north_service.group_report(TENANT_A, root_company=forbidden_company, report_name=SALES_REPORT)
		self.assertEqual(north_calls, [])

		own_report = north_service.group_report(TENANT_A, root_company=NORTH, report_name=SALES_REPORT)
		self.assertEqual([row["voucher"] for row in own_report.rows], ["SINV-A-02"])

		with self.assertRaises(TenantBoundaryError):
			north_service.hierarchy(TENANT_B)
		with self.assertRaises(TenantBoundaryError):
			north_service.group_report(TENANT_B, root_company=NORTH, report_name=SALES_REPORT)

		beta_service, _beta_calls = self.service_for(TENANT_B, BETA_USER)
		self.assertEqual([node.name for node in beta_service.hierarchy(TENANT_B).companies], [BETA_HOLDING, BETA_BRANCH])
		beta_report = beta_service.group_report(TENANT_B, root_company=BETA_HOLDING, report_name=SALES_REPORT)
		self.assertEqual([row["voucher"] for row in beta_report.rows], ["SINV-B-01", "SINV-B-02"])

		for denied_user in (RESTRICTED_USER, "Guest"):
			denied_service, denied_calls = self.service_for(TENANT_A, denied_user)
			with self.assertRaises(HierarchyPermissionError):
				denied_service.hierarchy(TENANT_A)
			with self.assertRaises(HierarchyPermissionError):
				denied_service.group_report(TENANT_A, root_company=NORTH, report_name=SALES_REPORT)
			self.assertEqual(denied_calls, [])


class FakeCompanyHierarchyContractTest(CompanyHierarchyContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.store = FakeOrgTenantStore()
		self.store.seed_tenant(
			TENANT_A,
			companies=TENANT_A_COMPANIES,
			user_roles={
				HOLDING_USER: (PERMITTED_ROLE,),
				NORTH_USER: (PERMITTED_ROLE,),
				PARENT_ONLY_USER: (PERMITTED_ROLE,),
				RESTRICTED_USER: (UNPERMITTED_ROLE,),
			},
			user_grants={
				HOLDING_USER: (CompanyGrant(HOLDING, include_descendants=True),),
				NORTH_USER: (CompanyGrant(NORTH), CompanyGrant(SOUTH, applicable_for="Leave Application")),
				PARENT_ONLY_USER: (CompanyGrant(HOLDING, include_descendants=False),),
			},
			reports={SALES_REPORT: TENANT_A_ROWS},
		)
		self.store.seed_tenant(
			TENANT_B,
			companies=TENANT_B_COMPANIES,
			user_roles={BETA_USER: (PERMITTED_ROLE,)},
			user_grants={BETA_USER: (CompanyGrant(BETA_HOLDING, include_descendants=True),)},
			reports={SALES_REPORT: TENANT_B_ROWS},
		)

	def service_for(self, tenant_id: str, user: str) -> tuple[CompanyHierarchyService, list]:
		port = FakeCompanyHierarchyPort(self.store, active_site=tenant_id, user=user, permitted_role=PERMITTED_ROLE)
		return CompanyHierarchyService(port), port.report_calls


class _Org01TrialSite:
	"""Isolated Frappe 16.68.0 + ERPNext 16.64.1 Company tree and User Permission stand-in."""

	def __init__(
		self,
		site_name: str,
		companies: tuple[CompanyNode, ...],
		rows: tuple[dict, ...],
		*,
		frappe_version: str = "16.68.0",
		erpnext_version: str = "16.64.1",
		erpnext_license: str = GPL_V3,
		in_test: bool = True,
		site_environment: str = "trial",
	) -> None:
		self.companies = {node.name: node for node in companies}
		self.rows, self.report_calls, self.created_roles = rows, [], set()
		self.user_roles = {
			HOLDING_USER: [PERMITTED_ROLE],
			NORTH_USER: [PERMITTED_ROLE],
			PARENT_ONLY_USER: [PERMITTED_ROLE],
			RESTRICTED_USER: [UNPERMITTED_ROLE],
			BETA_USER: [PERMITTED_ROLE],
		}
		self.raw_permissions = {
			HOLDING_USER: [(HOLDING, 0, None)],
			NORTH_USER: [(NORTH, 0, None), (SOUTH, 0, "Leave Application")],
			PARENT_ONLY_USER: [(HOLDING, 1, None)],
			BETA_USER: [(BETA_HOLDING, 0, None)],
		}
		self.user_defaults = {NORTH_USER: SOUTH}
		self.__version__ = frappe_version
		self._versions = {"frappe": frappe_version, "erpnext": erpnext_version}
		self._licenses = {"frappe": "MIT", "platform_core": "mit", "erpnext": erpnext_license}
		self.PermissionError, self.ValidationError, self.DoesNotExistError = (
			_StandInPermissionError,
			_StandInValidationError,
			_StandInDoesNotExistError,
		)
		self.flags = SimpleNamespace(in_test=in_test)
		self.conf = {"site_environment": site_environment}
		self.local = SimpleNamespace(site=site_name, response={}, response_headers={})
		self.session = SimpleNamespace(user=HOLDING_USER)
		self.form_dict: dict = {}
		self.cache = SimpleNamespace(get_value=lambda *_a, **_k: None, set_value=lambda *_a, **_k: None)
		self.defaults = SimpleNamespace(
			get_user_default=lambda key, user=None: self.user_defaults.get(user or self.session.user) if key == "Company" else None
		)
		self.db = SimpleNamespace(exists=self._exists, get_value=lambda *_a, **_k: None)

	def translate(self, text: str, context: str | None = None) -> str:
		return text

	def throw(self, message: str, exc=None) -> None:
		raise (exc or self.ValidationError)(message)

	def _exists(self, doctype: str, name: str) -> bool:
		if doctype == "DocType":
			return name in {"Company", INVOICE_DOCTYPE, "Report"}
		return name in self.created_roles if doctype == "Role" else (doctype == "Company" and name in self.companies)

	def get_hooks(self, hook_name: str, app_name: str | None = None):
		return [self._licenses[app_name]] if hook_name == "app_license" and app_name in self._licenses else []

	def get_attr(self, dotted_path: str):
		app_name, _dot, attr_name = dotted_path.partition(".")
		if attr_name == "__version__" and app_name in self._versions:
			return self._versions[app_name]
		raise AttributeError(dotted_path)

	def get_roles(self, user: str | None = None) -> list[str]:
		return list(self.user_roles.get(user or self.session.user, []))

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None, **_kw) -> bool:
		active_user = user or self.session.user
		if not active_user or active_user == "Guest":
			return False
		roles = set(self.get_roles(active_user))
		return True if ("System Manager" in roles or active_user == "Administrator") else (PERMITTED_ROLE in roles and ptype in {"read", "report", "select"})

	def get_user_permissions(self, user: str | None = None) -> dict[str, list[dict]]:
		active_user = user or self.session.user
		expanded: list[dict] = []
		for for_value, hide_descendants, applicable_for in self.raw_permissions.get(active_user, ()):
			root_node = self.companies.get(for_value)
			if root_node is None:
				continue
			expanded.append({"doc": root_node.name, "applicable_for": applicable_for, "is_default": 0})
			if not hide_descendants:
				for candidate in sorted(self.companies.values(), key=lambda entry: entry.lft):
					if root_node.lft < candidate.lft and candidate.rgt < root_node.rgt:
						expanded.append({"doc": candidate.name, "applicable_for": applicable_for, "is_default": 0})
		return {"Company": expanded} if expanded else {}

	def get_list(self, doctype: str, fields=None, filters=None, order_by=None, **_kw) -> list[dict]:
		if not self.has_permission(doctype, "read"):
			raise self.PermissionError(doctype)
		if doctype != "Company":
			return []
		nodes = sorted(self.companies.values(), key=lambda entry: entry.lft)
		if self.raw_permissions.get(self.session.user):
			allowed = {row["doc"] for row in self.get_user_permissions().get("Company", []) if not row.get("applicable_for")}
			nodes = [node for node in nodes if node.name in allowed]
		return [
			{"name": n.name, "company_name": n.company_name, "parent_company": n.parent_company, "is_group": int(n.is_group), "lft": n.lft, "rgt": n.rgt}
			for n in nodes
		]

	def get_meta(self, doctype: str):
		fields = [SimpleNamespace(fieldname="company", fieldtype="Link", options="Company")] if doctype == INVOICE_DOCTYPE else []
		return SimpleNamespace(fields=fields, is_tree=(doctype == "Company"), nsm_parent_field="parent_company")

	def get_doc(self, first, name: str | None = None):
		if isinstance(first, dict) and first.get("doctype") == "Role":
			return SimpleNamespace(insert=lambda: self.created_roles.add(first["role_name"]))
		if first == "Report" and name == SALES_REPORT:
			return SimpleNamespace(name=SALES_REPORT, ref_doctype=INVOICE_DOCTYPE, prepared_report=0, is_permitted=lambda: self.has_permission(INVOICE_DOCTYPE, "report"))
		raise self.DoesNotExistError(f"{first} {name}")

	def run_query_report(self, report_name: str, filters=None, ignore_prepared_report: bool = True):
		self.report_calls.append((report_name, dict(filters or {})))
		columns = [{"fieldname": "voucher", "fieldtype": "Data"}, {"fieldname": "company", "fieldtype": "Link", "options": "Company"}, {"fieldname": "amount", "fieldtype": "Currency"}]
		return {"columns": columns, "result": [dict(row) for row in self.rows]}

	@contextmanager
	def activate(self, user: str):
		previous_user = self.session.user
		self.session.user = user
		frappe_mod = types.ModuleType("frappe")
		frappe_mod.__dict__.update(self.__dict__)
		frappe_mod.__dict__["_"] = self.translate
		for method_name in ("throw", "get_hooks", "get_attr", "get_roles", "has_permission", "get_list", "get_meta", "get_doc"):
			setattr(frappe_mod, method_name, getattr(self, method_name))
		perms_mod, desk_mod, query_report_mod = types.ModuleType("frappe.permissions"), types.ModuleType("frappe.desk"), types.ModuleType("frappe.desk.query_report")
		perms_mod.get_user_permissions = self.get_user_permissions
		query_report_mod.run = self.run_query_report
		with patch.dict(sys.modules, {"frappe": frappe_mod, "frappe.permissions": perms_mod, "frappe.desk": desk_mod, "frappe.desk.query_report": query_report_mod}):
			try:
				yield frappe_mod
			finally:
				self.session.user = previous_user


class _ScopedHierarchyPort:
	def __init__(self, inner: CompanyHierarchyPort, site: _Org01TrialSite, user: str) -> None:
		self._inner, self._site, self._user = inner, site, user

	def active_tenant(self) -> str:
		with self._site.activate(self._user):
			return self._inner.active_tenant()

	def require_access(self, doctype: str | None = None, *, report_name: str | None = None) -> None:
		with self._site.activate(self._user):
			self._inner.require_access(doctype, report_name=report_name)

	def list_company_nodes(self):
		with self._site.activate(self._user):
			return self._inner.list_company_nodes()

	def list_user_grants(self, applicable_for: str | None = None):
		with self._site.activate(self._user):
			return self._inner.list_user_grants(applicable_for)

	def fetch_report_rows(self, report_name: str, companies):
		with self._site.activate(self._user):
			return self._inner.fetch_report_rows(report_name, companies)


class FrappeOrg01TrialContractTest(CompanyHierarchyContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.sites = {
			TENANT_A: _Org01TrialSite(TENANT_A, TENANT_A_COMPANIES, TENANT_A_ROWS),
			TENANT_B: _Org01TrialSite(TENANT_B, TENANT_B_COMPANIES, TENANT_B_ROWS),
		}
		for site in self.sites.values():
			site.user_roles["Administrator"] = ["System Manager"]
			with site.activate("Administrator") as runtime:
				ensure_org01_trial_roles(runtime)

	def service_for(self, tenant_id: str, user: str) -> tuple[CompanyHierarchyService, list]:
		site = self.sites[tenant_id]
		site.report_calls.clear()
		return CompanyHierarchyService(_ScopedHierarchyPort(FrappeCompanyHierarchyAdapter(), site, user)), site.report_calls


class PanelReportHierarchyTest(unittest.TestCase):
	"""Verify the existing panel report HTTP entry point enforces Company tree and sibling boundaries."""

	def _call_run_report(self, site: _Org01TrialSite, user: str, filters: dict | None = None) -> dict:
		def require_signed_in() -> str:
			if user == "Guest":
				raise site.PermissionError("Guest")
			return user

		with site.activate(user) as runtime, ExitStack() as stack:
			for target in (REPORTS_API, PANEL_REPORTS):
				stack.enter_context(patch.object(target, "frappe", runtime))
			stack.enter_context(patch.object(REPORTS_API, "require_session", require_signed_in))
			stack.enter_context(patch.object(PANEL_REPORTS, "report_gate", lambda *_a, **_k: None))
			entry = getattr(REPORTS_API.run_report, "__wrapped__", REPORTS_API.run_report)
			return entry(report_name=SALES_REPORT, filters=filters or {})

	def test_panel_run_report_allows_group_subtree_and_refuses_sibling_company(self) -> None:
		site_a = _Org01TrialSite(TENANT_A, TENANT_A_COMPANIES, TENANT_A_ROWS)
		group_reply = self._call_run_report(site_a, HOLDING_USER, {"company": HOLDING})
		self.assertEqual([row["voucher"] for row in group_reply["result"]], ["SINV-A-01", "SINV-A-02", "SINV-A-03"])

		child_scoped = self._call_run_report(site_a, HOLDING_USER, {"company": NORTH})
		self.assertEqual([row["voucher"] for row in child_scoped["result"]], ["SINV-A-02"])

		north_reply = self._call_run_report(site_a, NORTH_USER, {})
		self.assertEqual([row["voucher"] for row in north_reply["result"]], ["SINV-A-02"])

		site_a.report_calls.clear()
		for forbidden in (SOUTH, HOLDING, WEST):
			with self.assertRaises(_StandInPermissionError):
				self._call_run_report(site_a, NORTH_USER, {"company": forbidden})
		self.assertEqual(site_a.report_calls, [])


class Org01ProfileBoundaryAndAiContractTest(unittest.TestCase):
	def test_domain_module_has_no_framework_sql_network_or_generic_crud(self) -> None:
		tree = ast.parse(Path(company_hierarchy.__file__).read_text(encoding="utf-8"))
		imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
		imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
		self.assertLessEqual(imported, {"__future__", "collections", "dataclasses", "typing"})
		identifiers = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(identifiers & {"frappe", "erpnext", "Document", "sql", "requests", "model_gateway"})
		port_methods = {name for name in dir(CompanyHierarchyPort) if not name.startswith("_")}
		self.assertFalse(port_methods & {"create", "update", "delete", "save", "insert"})

	def test_org01_trial_profile_checks_versions_licenses_and_refuses_production(self) -> None:
		site = _Org01TrialSite(TENANT_A, TENANT_A_COMPANIES, TENANT_A_ROWS)
		with site.activate("Administrator") as runtime:
			report = verify_org01_trial_profile(runtime, ensure_compatible=True)
		self.assertTrue(report["compatible"])
		self.assertEqual((report["frappe_version"], report["erpnext_version"], report["erpnext_license_expected"]), ("16.68.0", "16.64.1", "GPL-3.0"))

		for bad_kwargs in ({"frappe_version": "15.9.0"}, {"erpnext_version": "17.0.0"}, {"erpnext_license": "Proprietary"}):
			bad_site = _Org01TrialSite(TENANT_A, TENANT_A_COMPANIES, TENANT_A_ROWS, **bad_kwargs)
			with bad_site.activate("Administrator") as runtime, self.assertRaises(IncompatibleTrialProfileError):
				verify_org01_trial_profile(runtime, ensure_compatible=True)

		for live_env in ("production", ""):
			live_site = _Org01TrialSite(TENANT_A, TENANT_A_COMPANIES, TENANT_A_ROWS, in_test=False, site_environment=live_env)
			with live_site.activate("Administrator") as runtime, self.assertRaises(ProductionTrialRefusedError):
				ensure_org01_trial_roles(runtime)
			self.assertEqual(live_site.created_roles, set())

	def test_ai_scope_contract_checks_permissions_and_model_outage_blocks_only_ai(self) -> None:
		site = _Org01TrialSite(TENANT_A, TENANT_A_COMPANIES, TENANT_A_ROWS)
		gateway_calls: list = []

		def fake_complete(route: str, messages: list, schema: dict | None = None, limit: int = 256) -> dict:
			gateway_calls.append((route, messages, schema, limit))
			return {"text": json.dumps({"company": NORTH, "reason": "Northern branch matches the request."})}

		gateway_stub = types.ModuleType("platform_core.model_gateway.api")
		gateway_stub.complete = fake_complete
		gateway_pkg = types.ModuleType("platform_core.model_gateway")
		gateway_pkg.api = gateway_stub
		gateway_modules = {"platform_core.model_gateway": gateway_pkg, "platform_core.model_gateway.api": gateway_stub}

		with site.activate(HOLDING_USER), patch.dict(sys.modules, gateway_modules):
			suggestion = suggest_company_scope("North branch revenue", route="assistant_default")
		self.assertEqual(suggestion, {"company": NORTH, "reason": "Northern branch matches the request.", "tenant_id": TENANT_A, "needs_human_approval": True})
		sent_payload = json.loads(gateway_calls[0][1][1]["content"])
		self.assertEqual([entry["name"] for entry in sent_payload["companies"]], [HOLDING, NORTH, SOUTH])

		gateway_stub.complete = lambda *_a, **_k: {"text": json.dumps({"company": SOUTH, "reason": "Sibling"})}
		with site.activate(NORTH_USER), patch.dict(sys.modules, gateway_modules), self.assertRaises(_StandInValidationError):
			suggest_company_scope("South branch", route="assistant_default")

		called_for_restricted: list = []
		gateway_stub.complete = lambda *_a, **_k: called_for_restricted.append(True)
		with site.activate(RESTRICTED_USER), patch.dict(sys.modules, gateway_modules), self.assertRaises(HierarchyPermissionError):
			suggest_company_scope("Any company", route="assistant_default")
		self.assertEqual(called_for_restricted, [])

		def broken_complete(*_a, **_k):
			raise TimeoutError("Model gateway timed out.")

		gateway_stub.complete = broken_complete
		with site.activate(HOLDING_USER), patch.dict(sys.modules, gateway_modules):
			with self.assertRaises(TimeoutError):
				suggest_company_scope("North branch", route="assistant_default")
			manual_hierarchy = tenant_company_hierarchy()
			manual_report = run_group_report(root_company=HOLDING, report_name=SALES_REPORT)
		self.assertEqual([node.name for node in manual_hierarchy.companies], [HOLDING, NORTH, SOUTH])
		self.assertEqual([row["voucher"] for row in manual_report.rows], ["SINV-A-01", "SINV-A-02", "SINV-A-03"])


if __name__ == "__main__":
	unittest.main()
