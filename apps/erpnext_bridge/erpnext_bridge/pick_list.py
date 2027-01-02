# SPDX-License-Identifier: MIT
"""CC-P698 (HYB-LOG03): ERPNext Pick List trace adapter and isolated `log03` trial profile."""

from __future__ import annotations

import operator
import re
import secrets
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

from platform_core.sdk import SDK_VERSION
from platform_core.sdk.business_documents import MAX_TEXT, BusinessDocumentRequestError
from platform_core.sdk.capabilities import parse_range

from erpnext_bridge.gateway import ErpnextDocumentGateway
from erpnext_bridge.pick_list_port import (
	BatchTrace,
	PickLineRecord,
	PickListDomainError,
	PickListRecord,
	SerialTrace,
	StalePickListVersionError,
	WarehouseTrace,
	complete_pick_list as domain_complete_pick_list,
	parse_serial_nos,
	trace_pick_list as domain_trace_pick_list,
)

TRIAL_ID = "log03"
PICK_LIST_DOCTYPE = "Pick List"
COMPANY_DOCTYPE = "Company"
ITEM_DOCTYPE = "Item"
WAREHOUSE_DOCTYPE = "Warehouse"
BATCH_DOCTYPE = "Batch"
SERIAL_NO_DOCTYPE = "Serial No"
BUNDLE_DOCTYPE = "Serial and Batch Bundle"

SUPPORTED_RANGES = {
	"frappe": ">=16.0.0,<17.0.0",
	"erpnext": ">=16.0.0,<17.0.0",
}
SDK_SUPPORTED_RANGE = ">=1.0.0,<2.0.0"
MIT_LICENSES = frozenset({"mit"})
GPL_LICENSES = frozenset({"gnu general public license (v3)", "gpl-3.0", "gpl-3.0-only", "gpl-3.0-or-later"})
APP_LICENSES = {
	"frappe": MIT_LICENSES,
	"erpnext": GPL_LICENSES,
	"platform_core": MIT_LICENSES,
	"erpnext_bridge": MIT_LICENSES,
}
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_OPERATORS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}


class IncompatibleLogisticsProfileError(ValueError):
	"""Installed app version, SDK range or licence fails the `log03` profile requirements."""


class ProductionTrialRefusedError(RuntimeError):
	"""The `log03` trial helper was invoked against a production site."""


def _version_in_range(version: object, supported_range: str) -> bool:
	matched = _RELEASE.fullmatch(version.strip()) if isinstance(version, str) else None
	if not matched:
		return False
	parsed = tuple(int(part) for part in matched.groups())
	return all(_OPERATORS[sign](parsed, bound) for sign, bound in parse_range(supported_range))


def _read_app_version(frappe_mod, app_name: str) -> str | None:
	if app_name == "frappe" and isinstance(getattr(frappe_mod, "__version__", None), str):
		return frappe_mod.__version__
	try:
		found = frappe_mod.get_attr(f"{app_name}.__version__")
	except Exception:
		return None
	return found if isinstance(found, str) else None


def _read_app_license(frappe_mod, app_name: str) -> str | None:
	try:
		declared = frappe_mod.get_hooks("app_license", app_name=app_name) or []
	except Exception:
		return None
	last = declared[-1] if isinstance(declared, list) and declared else declared
	return last.strip() if isinstance(last, str) and last.strip() else None


def verify_log03_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict[str, object]:
	"""Verify installed Frappe, ERPNext, SDK and bridge versions, compatibility ranges and licences."""
	if frappe_module is None:
		import frappe as frappe_module
	sdk_ok = _version_in_range(SDK_VERSION, SDK_SUPPORTED_RANGE)
	apps_report: list[dict[str, object]] = []
	for app_name in ("frappe", "erpnext", "platform_core", "erpnext_bridge"):
		version = _read_app_version(frappe_module, app_name)
		license_name = _read_app_license(frappe_module, app_name)
		supported_range = SUPPORTED_RANGES.get(app_name)
		range_ok = _version_in_range(version, supported_range) if supported_range else bool(version)
		license_ok = isinstance(license_name, str) and license_name.lower() in APP_LICENSES[app_name]
		app_ok = range_ok and license_ok and sdk_ok
		apps_report.append(
			{
				"app": app_name,
				"installed_version": version,
				"supported_range": supported_range,
				"sdk_version": SDK_VERSION,
				"sdk_range": SDK_SUPPORTED_RANGE,
				"license": license_name,
				"license_accepted": license_ok,
				"compatible": app_ok,
			}
		)
	compatible = all(bool(entry["compatible"]) for entry in apps_report)
	report: dict[str, object] = {
		"trial": TRIAL_ID,
		"sdk_version": SDK_VERSION,
		"sdk_range": SDK_SUPPORTED_RANGE,
		"apps": apps_report,
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleLogisticsProfileError(frappe_module._("The logistics profile is not compatible with this site."))
	return report


def ensure_log03_trial_ready(frappe_module=None) -> dict[str, object]:
	"""Verify the `log03` trial profile and refuse execution on production sites."""
	if frappe_module is None:
		import frappe as frappe_module
	conf = getattr(frappe_module, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower() if hasattr(conf, "get") else ""
	in_test = bool(getattr(getattr(frappe_module, "flags", None), "in_test", False)) or bool(
		conf.get("allow_tests") if hasattr(conf, "get") else False
	)
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError("log03 trial profile cannot run on a production site.")
	return verify_log03_profile(frappe_module, ensure_compatible=True)


def _clean_text(raw: object, label: str) -> str:
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > MAX_TEXT:
		raise BusinessDocumentRequestError(f"The {label} field must be text of 1 to {MAX_TEXT} characters.")
	return raw.strip()


def _as_decimal(raw: object) -> Decimal:
	if raw in (None, "") or isinstance(raw, bool):
		return Decimal("0")
	try:
		parsed = Decimal(str(raw).strip())
	except InvalidOperation:
		return Decimal("0")
	return parsed if parsed.is_finite() else Decimal("0")


class ErpnextPickListPort:
	"""Frappe Document API adapter loading Pick List, Warehouse, Batch and Serial No records."""

	def __init__(self, frappe_module=None) -> None:
		"""Bind the active Frappe module for one request."""
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module

	def _get_readable_doc(self, doctype: str, name: str, refusal: str):
		frappe = self._frappe
		does_not_exist = getattr(frappe, "DoesNotExistError", LookupError)
		try:
			doc = frappe.get_doc(doctype, name)
		except does_not_exist:
			return None
		if not frappe.has_permission(doctype, "read", doc=doc, throw=False):
			raise frappe.PermissionError(refusal)
		return doc

	def load_pick_list(self, name: str) -> PickListRecord:
		"""Load a Pick List and its rows through Frappe Document permissions."""
		frappe = self._frappe
		refusal = frappe._("You do not have permission to read pick lists.")
		doc = self._get_readable_doc(PICK_LIST_DOCTYPE, name, refusal)
		if doc is None:
			raise frappe.PermissionError(refusal)
		company = str(doc.get("company") or "").strip()
		company_doc = self._get_readable_doc(COMPANY_DOCTYPE, company, refusal)
		if company_doc is None:
			raise frappe.PermissionError(refusal)

		lines: list[PickLineRecord] = []
		for pos, row in enumerate(doc.get("locations") or (), start=1):
			item_code = str(row.get("item_code") or "").strip()
			warehouse = str(row.get("warehouse") or "").strip()
			item_doc = self._get_readable_doc(ITEM_DOCTYPE, item_code, refusal) if item_code else None
			has_serial = bool(int((item_doc.get("has_serial_no") if item_doc else 0) or 0))
			has_batch = bool(int((item_doc.get("has_batch_no") if item_doc else 0) or 0))

			batch_nos = [str(row.get("batch_no")).strip()] if row.get("batch_no") else []
			serial_nos = list(parse_serial_nos(row.get("serial_no")))
			bundle_id = str(row.get("serial_and_batch_bundle") or "").strip() or None
			bundle_wh: str | None = None
			if bundle_id:
				bundle_doc = self._get_readable_doc(BUNDLE_DOCTYPE, bundle_id, refusal)
				if bundle_doc is None or str(bundle_doc.get("company") or "").strip() != company:
					raise frappe.PermissionError(refusal)
				bundle_wh = str(bundle_doc.get("warehouse") or "").strip() or None
				for entry in bundle_doc.get("entries") or ():
					if entry.get("batch_no") and str(entry.get("batch_no")).strip() not in batch_nos:
						batch_nos.append(str(entry.get("batch_no")).strip())
					if entry.get("serial_no"):
						serial_nos.append(str(entry.get("serial_no")).strip())

			qty = _as_decimal(row.get("stock_qty") if row.get("stock_qty") not in (None, "") else row.get("qty"))
			lines.append(
				PickLineRecord(
					row_id=str(row.get("name") or f"row-{pos}"),
					idx=int(row.get("idx") or pos),
					item_code=item_code,
					warehouse=warehouse,
					qty=qty,
					picked_qty=_as_decimal(row.get("picked_qty")),
					has_serial_no=has_serial,
					has_batch_no=has_batch,
					batch_nos=tuple(batch_nos),
					serial_nos=tuple(serial_nos),
					bundle_id=bundle_id,
					bundle_warehouse=bundle_wh,
				)
			)

		return PickListRecord(
			name=str(doc.get("name")),
			company=company,
			purpose=str(doc.get("purpose") or ""),
			status=str(doc.get("status") or "Draft"),
			docstatus=int(doc.get("docstatus") or 0),
			version=str(doc.get("modified") or ""),
			scan_mode=bool(int(doc.get("scan_mode") or 0)),
			lines=tuple(lines),
		)

	def load_warehouses(self, names: tuple[str, ...]) -> dict[str, WarehouseTrace]:
		"""Load real Warehouse documents for the requested names."""
		refusal = self._frappe._("You do not have permission to read pick lists.")
		loaded: dict[str, WarehouseTrace] = {}
		for name in names:
			doc = self._get_readable_doc(WAREHOUSE_DOCTYPE, name, refusal)
			if doc is not None:
				loaded[name] = WarehouseTrace(
					name=str(doc.get("name")),
					company=str(doc.get("company") or ""),
					warehouse_name=str(doc.get("warehouse_name") or doc.get("name") or ""),
					is_group=bool(int(doc.get("is_group") or 0)),
					is_rejected=bool(int(doc.get("is_rejected_warehouse") or 0)),
				)
		return loaded

	def load_batches(self, names: tuple[str, ...]) -> dict[str, BatchTrace]:
		"""Load real Batch documents (`Batch.item`, `expiry_date`, `disabled`) for the requested names."""
		refusal = self._frappe._("You do not have permission to read pick lists.")
		loaded: dict[str, BatchTrace] = {}
		for name in names:
			doc = self._get_readable_doc(BATCH_DOCTYPE, name, refusal)
			if doc is not None:
				expiry = doc.get("expiry_date")
				loaded[name] = BatchTrace(
					name=str(doc.get("name")),
					item_code=str(doc.get("item") or doc.get("item_code") or ""),
					expiry_date=str(expiry) if expiry else None,
					disabled=bool(int(doc.get("disabled") or 0)),
				)
		return loaded

	def load_serials(self, names: tuple[str, ...]) -> dict[str, SerialTrace]:
		"""Load real Serial No documents (`warehouse`, `batch_no`, `status`, `company`) by name."""
		refusal = self._frappe._("You do not have permission to read pick lists.")
		loaded: dict[str, SerialTrace] = {}
		for name in names:
			doc = self._get_readable_doc(SERIAL_NO_DOCTYPE, name, refusal)
			if doc is not None:
				wh = doc.get("warehouse")
				batch = doc.get("batch_no")
				loaded[name] = SerialTrace(
					name=str(doc.get("name")),
					item_code=str(doc.get("item_code") or ""),
					warehouse=str(wh).strip() if wh else None,
					company=str(doc.get("company") or ""),
					batch_no=str(batch).strip() if batch else None,
					status=str(doc.get("status") or "Active"),
				)
		return loaded

	def submit_pick_list(self, name: str, expected_version: str) -> PickListRecord:
		"""Submit the verified Pick List document after checking submit permission and version."""
		frappe = self._frappe
		refusal = frappe._("You do not have permission to complete pick lists.")
		doc = self._get_readable_doc(PICK_LIST_DOCTYPE, name, refusal)
		if doc is None or not frappe.has_permission(PICK_LIST_DOCTYPE, "submit", doc=doc, throw=False):
			raise frappe.PermissionError(refusal)
		if str(doc.get("modified") or "") != str(expected_version).strip():
			raise frappe.TimestampMismatchError(
				frappe._("The pick list changed after it was opened. Reload it and try again.")
			)
		doc.submit()
		return self.load_pick_list(name)


class ErpnextPickListService:
	"""Application service presenting and completing ERPNext Pick Lists with serial and batch traces."""

	def __init__(
		self,
		frappe_module=None,
		gateway: ErpnextDocumentGateway | None = None,
		port: ErpnextPickListPort | None = None,
	) -> None:
		"""Wire Frappe, the ERPNext availability gateway and the Pick List trace port."""
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)
		self._port = port or ErpnextPickListPort(frappe_module=frappe_module)

	def _require_signed_in_user(self, refusal: str) -> None:
		user = getattr(getattr(self._frappe, "session", None), "user", None)
		if not isinstance(user, str) or not user.strip() or user.strip() == "Guest":
			raise self._frappe.PermissionError(refusal)

	def _require_human_session(self) -> None:
		frappe = self._frappe
		local_ctx = getattr(frappe, "local", None)
		session_obj = getattr(frappe, "session", None)
		user = getattr(session_obj, "user", None)
		header_reader = getattr(frappe, "get_request_header", None)
		auth_header = header_reader("Authorization") if callable(header_reader) else None
		refusal = frappe._("Only a signed-in human may complete a pick list.")
		if (
			not isinstance(user, str)
			or user in ("", "Guest")
			or bool(getattr(local_ctx, "yz_agent", None))
			or bool(getattr(local_ctx, "mcp_oauth", None))
			or bool(getattr(local_ctx, "yz_agent_scope", None))
			or bool(auth_header)
		):
			raise frappe.PermissionError(refusal)
		request_obj = getattr(local_ctx, "request", None)
		if request_obj is None:
			raise frappe.PermissionError(refusal)
		if getattr(request_obj, "method", "POST") not in ("GET", "HEAD", "OPTIONS"):
			session_data = getattr(session_obj, "data", None)
			expected_csrf = session_data.get("csrf_token") if isinstance(session_data, Mapping) else None
			sent_csrf = header_reader("X-Frappe-CSRF-Token") if callable(header_reader) else None
			if not expected_csrf or not sent_csrf or not secrets.compare_digest(str(sent_csrf), str(expected_csrf)):
				raise frappe.PermissionError(refusal)

	def _require_compatible_profile(self) -> None:
		self._gateway.require_erpnext("pick_list")
		try:
			verify_log03_profile(self._frappe, ensure_compatible=True)
		except IncompatibleLogisticsProfileError as err:
			raise BusinessDocumentRequestError(str(err), reason="incompatible_profile") from err

	def get_pick_list_trace(self, *, pick_list: str) -> dict[str, object]:
		"""Return one Pick List mapped to real Warehouse, Batch and Serial No sources."""
		frappe = self._frappe
		self._require_signed_in_user(frappe._("You do not have permission to read pick lists."))
		self._require_compatible_profile()
		clean_name = _clean_text(pick_list, "pick_list")
		if not frappe.has_permission(PICK_LIST_DOCTYPE, "read", throw=False):
			raise frappe.PermissionError(frappe._("You do not have permission to read pick lists."))
		return domain_trace_pick_list(clean_name, self._port)

	def complete_pick_list(self, *, pick_list: str, expected_version: str) -> dict[str, object]:
		"""Complete a Pick List in a human session after verifying row warehouse serial traces."""
		frappe = self._frappe
		self._require_human_session()
		self._require_compatible_profile()
		clean_name = _clean_text(pick_list, "pick_list")
		clean_version = _clean_text(expected_version, "expected_version")
		if not frappe.has_permission(PICK_LIST_DOCTYPE, "submit", throw=False):
			raise frappe.PermissionError(frappe._("You do not have permission to complete pick lists."))
		try:
			return domain_complete_pick_list(clean_name, clean_version, self._port)
		except StalePickListVersionError as stale:
			timestamp_err = getattr(frappe, "TimestampMismatchError", RuntimeError)
			raise timestamp_err(frappe._(str(stale))) from stale
		except PickListDomainError as domain_err:
			raise BusinessDocumentRequestError(frappe._(str(domain_err)), reason=domain_err.reason) from domain_err
