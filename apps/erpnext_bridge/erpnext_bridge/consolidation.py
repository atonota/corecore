# SPDX-License-Identifier: MIT
"""ERPNext 16 Consolidated Financial Statement adapter and org02 trial profile check (CC-P677)."""

from __future__ import annotations

import operator
import re
from collections.abc import Mapping

from platform_core.sdk import SDK_VERSION
from platform_core.sdk.business_documents import SALES_INVOICE, BusinessDocumentRequestError
from platform_core.sdk.capabilities import parse_range

from erpnext_bridge.accounting import (
	COMPANY_DOCTYPE,
	DEFAULT_CURRENCY,
	REPORT_DOCTYPE,
	ErpnextReportRunner,
	FrappeQueryReportRunner,
	_column_fieldnames,
	_row_mapping,
)
from erpnext_bridge.consolidation_domain import (
	CONSOLIDATED_REPORT,
	PROFIT_AND_LOSS,
	ConsolidationPermissionError,
	ConsolidationQuery,
	ConsolidationRequestError,
	RawConsolidationSlice,
	consolidate_permitted_group,
)
from erpnext_bridge.gateway import ErpnextDocumentGateway

TRIAL_ID = "org02"
ACCOUNT_DOCTYPE = "Account"
GL_ENTRY_DOCTYPE = "GL Entry"
FISCAL_YEAR_DOCTYPE = "Fiscal Year"
FRAPPE_RANGE = ">=16.0.0,<17.0.0"
ERPNEXT_RANGE = ">=16.0.0,<17.0.0"
SDK_RANGE = ">=1.0.0,<2.0.0"
MIT_LICENSES = frozenset({"mit"})
GPL_LICENSES = frozenset({"gnu general public license (v3)", "gpl-3.0", "gpl-3.0-only", "gpl-3.0-or-later"})
_RELEASE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_OPERATORS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}


class IncompatibleTrialProfileError(ValueError):
	"""Installed Frappe or ERPNext version, licence or site state fails the org02 profile."""


class ProductionTrialRefusedError(RuntimeError):
	"""The org02 trial profile guard refuses execution against production sites."""


def _version_in_range(version_text: object, supported_range: str) -> bool:
	matched = _RELEASE_VERSION.fullmatch(version_text.strip()) if isinstance(version_text, str) else None
	if not matched:
		return False
	parsed = tuple(int(part) for part in matched.groups())
	return all(_OPERATORS[sign](parsed, bound) for sign, bound in parse_range(supported_range))


def _app_version(runtime, app_name: str) -> str | None:
	if app_name == "frappe":
		direct = getattr(runtime, "__version__", None)
		if isinstance(direct, str):
			return direct
	try:
		loaded = runtime.get_attr(f"{app_name}.__version__")
	except Exception:
		return None
	return loaded if isinstance(loaded, str) else None


def _app_license(runtime, app_name: str) -> str | None:
	try:
		declared = runtime.get_hooks("app_license", app_name=app_name) or []
	except Exception:
		return None
	entry = declared[-1] if isinstance(declared, list) and declared else declared
	return entry.strip() if isinstance(entry, str) and entry.strip() else None


def _site_conf(runtime) -> Mapping[str, object]:
	conf = getattr(runtime, "conf", None)
	if not hasattr(conf, "get"):
		conf = getattr(getattr(runtime, "local", None), "conf", None)
	return conf if hasattr(conf, "get") else {}


def _erpnext_open_on_site(runtime) -> bool:
	installed_reader = getattr(runtime, "get_installed_apps", None)
	installed = set(installed_reader() or ()) if callable(installed_reader) else set()
	if "erpnext" not in installed:
		return False
	conf = _site_conf(runtime)
	closed = conf.get("closed_app_modules")
	if closed is not None and (not isinstance(closed, list) or "erpnext" in closed):
		return False
	subscriptions = conf.get("platform_subscriptions")
	if isinstance(subscriptions, Mapping) and "erpnext" in subscriptions:
		from platform_core import subscription

		return bool(subscription.module_endpoints_open("erpnext"))
	return True


def verify_org02_trial_profile(
	frappe_module=None,
	*,
	ensure_compatible: bool = False,
	refuse_production: bool = False,
) -> dict:
	"""Verify Frappe 16, ERPNext 16, SDK 1.x and MIT/GPL-3.0 licences; refuse production trials."""
	if frappe_module is None:
		import frappe as frappe_module
	conf = _site_conf(frappe_module)
	if refuse_production:
		site_env = str(conf.get("site_environment") or "").strip().lower()
		in_test = bool(getattr(getattr(frappe_module, "flags", None), "in_test", False)) or bool(conf.get("allow_tests"))
		if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
			raise ProductionTrialRefusedError("org02 trial profile cannot be installed or run on a production site.")
	frappe_ver = _app_version(frappe_module, "frappe")
	erpnext_ver = _app_version(frappe_module, "erpnext")
	frappe_lic = _app_license(frappe_module, "frappe")
	core_lic = _app_license(frappe_module, "platform_core")
	bridge_lic = _app_license(frappe_module, "erpnext_bridge")
	erpnext_lic = _app_license(frappe_module, "erpnext")
	mit_ok = all(isinstance(lic, str) and lic.lower() in MIT_LICENSES for lic in (frappe_lic, core_lic, bridge_lic) if lic is not None)
	gpl_ok = isinstance(erpnext_lic, str) and erpnext_lic.lower() in GPL_LICENSES
	compatible = (
		_version_in_range(frappe_ver, FRAPPE_RANGE)
		and _version_in_range(erpnext_ver, ERPNEXT_RANGE)
		and _version_in_range(SDK_VERSION, SDK_RANGE)
		and mit_ok
		and gpl_ok
		and _erpnext_open_on_site(frappe_module)
	)
	profile_report = {
		"trial": TRIAL_ID,
		"frappe_version": frappe_ver,
		"frappe_range": FRAPPE_RANGE,
		"erpnext_version": erpnext_ver,
		"erpnext_range": ERPNEXT_RANGE,
		"erpnext_license": erpnext_lic,
		"sdk_version": SDK_VERSION,
		"sdk_range": SDK_RANGE,
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleTrialProfileError(
			f"org02 requires Frappe {FRAPPE_RANGE} (MIT), ERPNext {ERPNEXT_RANGE} (GPL-3.0) and SDK {SDK_RANGE}."
		)
	return profile_report


class ErpnextConsolidationAdapter:
	"""Frappe/ERPNext adapter running Consolidated Financial Statement with unmerged columns."""

	def __init__(
		self,
		frappe_module=None,
		gateway: ErpnextDocumentGateway | None = None,
		report_runner: ErpnextReportRunner | None = None,
	) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)
		self._report_runner = report_runner or FrappeQueryReportRunner()

	def _refusal_message(self) -> str:
		return self._frappe._("You do not have permission to read consolidated group financial statements.")

	def _require_permissions_and_root(self, company_name: str):
		frappe = self._frappe
		refusal = self._refusal_message()
		session_user = getattr(getattr(frappe, "session", None), "user", None)
		if not isinstance(session_user, str) or not session_user.strip() or session_user.strip() == "Guest":
			raise frappe.PermissionError(refusal)
		self._gateway.require_erpnext(SALES_INVOICE)
		try:
			verify_org02_trial_profile(frappe, ensure_compatible=True)
		except IncompatibleTrialProfileError as incompatible:
			raise BusinessDocumentRequestError(str(incompatible)) from incompatible
		for required_doctype in (COMPANY_DOCTYPE, ACCOUNT_DOCTYPE, GL_ENTRY_DOCTYPE):
			if not frappe.has_permission(required_doctype, "read", throw=False, ignore_share_permissions=True):
				raise frappe.PermissionError(refusal)
		if not frappe.has_permission(ACCOUNT_DOCTYPE, "report", throw=False):
			raise frappe.PermissionError(refusal)
		does_not_exist = getattr(frappe, "DoesNotExistError", LookupError)
		try:
			report_doc = frappe.get_doc(REPORT_DOCTYPE, CONSOLIDATED_REPORT)
			root_doc = frappe.get_doc(COMPANY_DOCTYPE, company_name)
		except does_not_exist as missing:
			raise frappe.PermissionError(refusal) from missing
		permitted_check = getattr(report_doc, "is_permitted", None)
		if not callable(permitted_check) or not permitted_check():
			raise frappe.PermissionError(refusal)
		if not frappe.has_permission(COMPANY_DOCTYPE, "read", doc=root_doc, throw=False):
			raise frappe.PermissionError(refusal)
		return root_doc

	def _discover_permitted_tree(self, root_doc, root_name: str) -> tuple[list[str], int]:
		frappe = self._frappe
		root_lft, root_rgt = root_doc.get("lft"), root_doc.get("rgt")
		has_bounds = isinstance(root_lft, int) and isinstance(root_rgt, int) and root_rgt >= root_lft
		list_filters = {"lft": [">=", root_lft], "rgt": ["<=", root_rgt]} if has_bounds else {}
		listed = frappe.get_list(
			COMPANY_DOCTYPE,
			filters=list_filters,
			fields=["name", "parent_company", "lft", "rgt"],
			order_by="lft asc",
			limit_page_length=200,
		) or []
		permitted: list[str] = [root_name]
		for row in listed:
			candidate = row.get("name")
			if not isinstance(candidate, str) or candidate in permitted:
				continue
			if not has_bounds and row.get("parent_company") != root_name:
				continue
			if frappe.has_permission(COMPANY_DOCTYPE, "read", doc=candidate, throw=False):
				permitted.append(candidate)
		expected_total = ((root_rgt - root_lft + 1) // 2) if has_bounds else len(permitted)
		return permitted, expected_total

	def _resolve_fiscal_year(self, iso_date: str) -> str:
		frappe = self._frappe
		if frappe.has_permission(FISCAL_YEAR_DOCTYPE, "read", throw=False):
			matched = frappe.get_list(
				FISCAL_YEAR_DOCTYPE,
				filters={"year_start_date": ["<=", iso_date], "year_end_date": [">=", iso_date]},
				fields=["name"],
				limit_page_length=1,
			)
			if matched and isinstance(matched[0].get("name"), str):
				return matched[0]["name"]
		return iso_date[:4]

	def fetch_slice(self, query: ConsolidationQuery) -> RawConsolidationSlice:
		"""Execute ERPNext Consolidated Financial Statement and strip inaccessible company columns."""
		frappe = self._frappe
		refusal = self._refusal_message()
		root_doc = self._require_permissions_and_root(query.company)
		permitted_companies, expected_tree_size = self._discover_permitted_tree(root_doc, query.company)
		pre_omitted = max(0, expected_tree_size - len(permitted_companies))
		is_group = bool(int(root_doc.get("is_group") or 0))
		if (is_group or expected_tree_size > 1) and expected_tree_size > 1 and len(permitted_companies) <= 1:
			raise frappe.PermissionError(refusal)
		if query.require_complete_group and pre_omitted > 0:
			raise frappe.PermissionError(refusal)

		currency = query.currency or str(root_doc.get("default_currency") or DEFAULT_CURRENCY).strip().upper()
		report_filters: dict[str, object] = {
			"company": query.company,
			"filter_based_on": "Date Range",
			"period_start_date": query.from_date,
			"period_end_date": query.to_date,
			"from_fiscal_year": self._resolve_fiscal_year(query.from_date),
			"to_fiscal_year": self._resolve_fiscal_year(query.to_date),
			"report": query.statement,
			"presentation_currency": currency,
			"accumulated_in_group_company": 0,
			"include_default_book_entries": 1,
		}
		report_output = self._report_runner.run(CONSOLIDATED_REPORT, report_filters)
		columns = report_output.get("columns")
		report_companies = [
			col["company_name"]
			for col in (columns if isinstance(columns, list | tuple) else ())
			if isinstance(col, Mapping) and isinstance(col.get("company_name"), str)
		]
		permitted_set = set(permitted_companies)
		ordered_permitted = tuple(comp for comp in report_companies if comp in permitted_set) or tuple(permitted_companies)
		unpermitted_columns = [comp for comp in report_companies if comp not in permitted_set]
		omitted_count = max(pre_omitted, len(unpermitted_columns))

		fieldnames = _column_fieldnames(columns)
		raw_rows = report_output.get("result")
		stripped_rows: list[dict[str, object]] = []
		for raw_entry in (raw_rows if isinstance(raw_rows, list | tuple) else ()):
			mapped = _row_mapping(raw_entry, fieldnames)
			if not mapped:
				continue
			stripped_rows.append({
				"account": mapped.get("account"),
				"account_name": mapped.get("account_name"),
				"parent_account": mapped.get("parent_account"),
				"root_type": mapped.get("root_type"),
				"indent": mapped.get("indent"),
				"amounts": {comp: mapped.get(comp, 0) for comp in ordered_permitted},
			})
		return RawConsolidationSlice(
			company=query.company,
			statement=query.statement,
			currency=currency,
			period_start=query.from_date,
			period_end=query.to_date,
			permitted_companies=ordered_permitted,
			omitted_company_count=omitted_count,
			rows=tuple(stripped_rows),
		)


class ErpnextConsolidationService:
	"""Application service binding `ErpnextConsolidationAdapter` to pure group consolidation rules."""

	def __init__(
		self,
		frappe_module=None,
		gateway: ErpnextDocumentGateway | None = None,
		report_runner: ErpnextReportRunner | None = None,
	) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._adapter = ErpnextConsolidationAdapter(
			frappe_module=frappe_module, gateway=gateway, report_runner=report_runner
		)

	def _mark_private_headers(self) -> None:
		headers = getattr(getattr(self._frappe, "local", None), "response_headers", None)
		if hasattr(headers, "update"):
			headers.update({"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

	def get_consolidated_financial_statement(
		self,
		*,
		company: str,
		from_date: str,
		to_date: str,
		statement: str = PROFIT_AND_LOSS,
		currency: str | None = None,
		require_complete_group: object = False,
	) -> dict:
		"""Run permitted group company consolidation and guard against misleading group totals."""
		try:
			query = ConsolidationQuery.from_inputs(
				company=company,
				from_date=from_date,
				to_date=to_date,
				statement=statement,
				currency=currency,
				require_complete_group=require_complete_group,
			)
			consolidated = consolidate_permitted_group(query, self._adapter)
		except ConsolidationRequestError as bad_request:
			raise BusinessDocumentRequestError(str(bad_request)) from bad_request
		except ConsolidationPermissionError as denied:
			raise self._frappe.PermissionError(
				self._frappe._("You do not have permission to read consolidated group financial statements.")
			) from denied
		self._mark_private_headers()
		return consolidated
