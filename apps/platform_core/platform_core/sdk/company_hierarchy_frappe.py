# SPDX-License-Identifier: MIT
"""CC-P676 (HYB-ORG01): Frappe Company tree adapter, org01 trial profile and AI scope suggestion."""

from __future__ import annotations

import json
import operator
import re
from collections.abc import Mapping, Sequence

from platform_core.sdk import SDK_VERSION
from platform_core.sdk.capabilities import parse_range
from platform_core.sdk.company_hierarchy import (
	CompanyGrant,
	CompanyHierarchyService,
	CompanyNode,
	GroupReportView,
	HierarchyPermissionError,
	HierarchyView,
	company_node_from_row,
)

CONTEXT = "platform_core.sdk.company_hierarchy"
TRIAL_ID = "org01"
COMPANY_DOCTYPE = "Company"
REPORT_DOCTYPE = "Report"
COMPANY_FIELDS = ["name", "company_name", "parent_company", "is_group", "lft", "rgt"]
PERMITTED_ROLE = "ORG01 Hierarchy Reader"
UNPERMITTED_ROLE = "ORG01 Restricted Viewer"
FRAPPE_RANGE = ">=16.0.0,<17.0.0"
ERPNEXT_RANGE = ">=16.0.0,<17.0.0"
SDK_RANGE = ">=1.0.0,<2.0.0"
MIT_LICENSES = frozenset({"mit"})
GPL3_LICENSES = frozenset({"gnu general public license (v3)", "gpl-3.0", "gpl-3.0-only", "gpl-3.0-or-later"})
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_OPERATORS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}
SCOPE_SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["company", "reason"],
	"properties": {"company": {"type": "string", "maxLength": 140}, "reason": {"type": "string", "maxLength": 500}},
}


class IncompatibleTrialProfileError(ValueError):
	"""Installed version or licence is outside the supported org01 trial range."""


class ProductionTrialRefusedError(RuntimeError):
	"""The org01 trial roles are refused on production sites."""


def _frappe(explicit=None):
	if explicit is not None:
		return explicit
	import frappe

	return frappe


def _version_in_range(version: object, supported_range: str) -> bool:
	matched = _RELEASE.fullmatch(version.strip()) if isinstance(version, str) else None
	if not matched:
		return False
	parsed = tuple(int(part) for part in matched.groups())
	return all(_OPERATORS[sign](parsed, bound) for sign, bound in parse_range(supported_range))


def _app_version(runtime, app_name: str) -> str | None:
	if app_name == "frappe" and isinstance(getattr(runtime, "__version__", None), str):
		return runtime.__version__
	not_installed = getattr(runtime, "AppNotInstalledError", ImportError)
	caught = (not_installed, AttributeError, ImportError, LookupError) if isinstance(not_installed, type) else (AttributeError, ImportError, LookupError)
	try:
		found = runtime.get_attr(f"{app_name}.__version__")
	except caught:
		return None
	return found if isinstance(found, str) else None


def _declared_license(runtime, app_name: str) -> str | None:
	declared = runtime.get_hooks("app_license", app_name=app_name) or []
	chosen = declared[-1] if isinstance(declared, list) and declared else declared
	return chosen.strip() if isinstance(chosen, str) and chosen.strip() else None


def verify_org01_trial_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict:
	"""Verify installed Frappe, SDK and ERPNext versions, supported ranges and licences."""
	runtime = _frappe(frappe_module)
	frappe_version, erpnext_version = _app_version(runtime, "frappe"), _app_version(runtime, "erpnext")
	frappe_license, core_license = _declared_license(runtime, "frappe"), _declared_license(runtime, "platform_core")
	erpnext_license = _declared_license(runtime, "erpnext")
	mit_ok = all(isinstance(lic, str) and lic.lower() in MIT_LICENSES for lic in (frappe_license, core_license))
	gpl_ok = isinstance(erpnext_license, str) and erpnext_license.lower() in GPL3_LICENSES
	compatible = (
		_version_in_range(frappe_version, FRAPPE_RANGE)
		and _version_in_range(SDK_VERSION, SDK_RANGE)
		and _version_in_range(erpnext_version, ERPNEXT_RANGE)
		and mit_ok
		and gpl_ok
		and bool(runtime.db.exists("DocType", COMPANY_DOCTYPE))
	)
	report = {
		"trial": TRIAL_ID,
		"frappe_version": frappe_version,
		"frappe_range": FRAPPE_RANGE,
		"sdk_version": SDK_VERSION,
		"sdk_range": SDK_RANGE,
		"erpnext_version": erpnext_version,
		"erpnext_range": ERPNEXT_RANGE,
		"erpnext_license": erpnext_license,
		"erpnext_license_expected": "GPL-3.0",
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleTrialProfileError("org01 requires Frappe 16 (MIT), SDK 1 (MIT) and ERPNext 16 (GPL-3.0).")
	return report


def ensure_org01_trial_roles(frappe_module=None) -> dict:
	"""Create isolated org01 trial roles on a trial or test site only, refusing production."""
	runtime = _frappe(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	in_test = bool(getattr(getattr(runtime, "flags", None), "in_test", False)) or bool(conf.get("allow_tests"))
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError("org01 trial setup cannot run on a production site.")
	profile = verify_org01_trial_profile(runtime, ensure_compatible=True)
	for role_name in (PERMITTED_ROLE, UNPERMITTED_ROLE):
		if not runtime.db.exists("Role", role_name):
			runtime.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert()
	return {**profile, "roles": [PERMITTED_ROLE, UNPERMITTED_ROLE]}


class FrappeCompanyHierarchyAdapter:
	"""Adapter reading Company tree, User Permission grants and query reports from the active Frappe site."""

	def __init__(self, frappe_module=None) -> None:
		self._explicit_frappe = frappe_module

	def _runtime(self):
		return _frappe(self._explicit_frappe)

	def _session_user(self, runtime) -> str:
		user = getattr(getattr(runtime, "session", None), "user", None)
		return user.strip() if isinstance(user, str) else ""

	def active_tenant(self) -> str:
		"""Return the active Frappe site name."""
		site = getattr(getattr(self._runtime(), "local", None), "site", None)
		return site.strip() if isinstance(site, str) else ""

	def require_access(self, doctype: str | None = None, *, report_name: str | None = None) -> None:
		"""Check session user, Company read permission and optional report permission."""
		runtime = self._runtime()
		user = self._session_user(runtime)
		if not user or user == "Guest" or not runtime.has_permission(COMPANY_DOCTYPE, "read"):
			raise HierarchyPermissionError("You do not have permission to read the company hierarchy.")
		if doctype and doctype != COMPANY_DOCTYPE:
			if not runtime.has_permission(doctype, "read") or (report_name and not runtime.has_permission(doctype, "report")):
				raise HierarchyPermissionError("You do not have permission to run this company report.")
		if report_name:
			not_found = getattr(runtime, "DoesNotExistError", LookupError)
			try:
				report_doc = runtime.get_doc(REPORT_DOCTYPE, report_name)
			except not_found as missing:
				raise HierarchyPermissionError("You do not have permission to run this company report.") from missing
			permitted_fn = getattr(report_doc, "is_permitted", None)
			if not callable(permitted_fn) or not permitted_fn():
				raise HierarchyPermissionError("You do not have permission to run this company report.")

	def list_company_nodes(self) -> Sequence[CompanyNode]:
		"""Read visible Company tree nodes of the active site without importing ERPNext."""
		runtime = self._runtime()
		self.require_access(COMPANY_DOCTYPE)
		if not runtime.db.exists("DocType", COMPANY_DOCTYPE):
			return ()
		rows = runtime.get_list(COMPANY_DOCTYPE, fields=COMPANY_FIELDS, order_by="lft asc")
		return tuple(company_node_from_row(row) for row in (rows or ()))

	def list_user_grants(self, applicable_for: str | None = None) -> Sequence[CompanyGrant] | None:
		"""Read Frappe User Permission grants for Company (descendants already expanded by Frappe)."""
		runtime = self._runtime()
		user = self._session_user(runtime)
		if user == "Administrator":
			return None
		from frappe.permissions import get_user_permissions

		entries = get_user_permissions(user).get(COMPANY_DOCTYPE, [])
		if not entries:
			return None
		return tuple(
			CompanyGrant(
				str(row["doc"]),
				include_descendants=False,
				applicable_for=str(row["applicable_for"]) if row.get("applicable_for") else None,
			)
			for row in entries
			if row.get("doc")
		)

	def fetch_report_rows(self, report_name: str, companies: Sequence[str]) -> Sequence[Mapping[str, object]]:
		"""Run the query report on the active site for the permitted companies."""
		from frappe.desk.query_report import run

		report_output = run(report_name=report_name, filters={"company": list(companies)}, ignore_prepared_report=True) or {}
		fieldnames = [col.get("fieldname", "") if isinstance(col, Mapping) else "" for col in (report_output.get("columns") or ())]
		normalized: list[dict[str, object]] = []
		for raw_row in report_output.get("result") or ():
			if isinstance(raw_row, Mapping):
				normalized.append(dict(raw_row))
			elif isinstance(raw_row, list | tuple) and fieldnames:
				normalized.append({name: raw_row[idx] for idx, name in enumerate(fieldnames) if name and idx < len(raw_row)})
		return normalized


def tenant_company_hierarchy(
	*, root_company: str | None = None, tenant_id: str | None = None, frappe_module=None
) -> HierarchyView:
	"""Return the permitted company hierarchy of the active tenant site."""
	adapter = FrappeCompanyHierarchyAdapter(frappe_module)
	return CompanyHierarchyService(adapter).hierarchy(adapter.active_tenant() if tenant_id is None else tenant_id, root_company=root_company)


def run_group_report(
	*, root_company: str, report_name: str, ref_doctype: str = "Sales Invoice", tenant_id: str | None = None, frappe_module=None
) -> GroupReportView:
	"""Run a group report across permitted companies in root_company's subtree on the active site."""
	adapter = FrappeCompanyHierarchyAdapter(frappe_module)
	target_tenant = adapter.active_tenant() if tenant_id is None else tenant_id
	return CompanyHierarchyService(adapter).group_report(
		target_tenant, root_company=root_company, report_name=report_name, ref_doctype=ref_doctype
	)


def suggest_company_scope(question: str, route: str, *, frappe_module=None) -> dict:
	"""Propose one permitted company from the caller's hierarchy via the model gateway without writing."""
	runtime = _frappe(frappe_module)
	hierarchy_view = tenant_company_hierarchy(frappe_module=runtime)
	allowed_names = {node.name for node in hierarchy_view.companies}
	catalog = [{"name": node.name, "parent_company": node.parent_company, "is_group": node.is_group} for node in hierarchy_view.companies]
	from platform_core.model_gateway import api

	messages = [
		{"role": "system", "content": "Select one permitted company from the tenant hierarchy."},
		{"role": "user", "content": json.dumps({"question": question, "companies": catalog})},
	]
	answer = json.loads(api.complete(route, messages, schema=SCOPE_SUGGESTION_SCHEMA, limit=256)["text"])
	chosen = answer.get("company")
	if not isinstance(chosen, str) or chosen not in allowed_names:
		raise runtime.ValidationError(runtime._("The suggested company is not in your permitted hierarchy.", context=CONTEXT))
	return {"company": chosen, "reason": str(answer.get("reason") or ""), "tenant_id": hierarchy_view.tenant_id, "needs_human_approval": True}
