# SPDX-License-Identifier: MIT
"""CC-P695 (HYB-DDD10): Frappe Document adapter and isolated ddd10 trial profile."""

from __future__ import annotations

import operator
import re
from contextlib import contextmanager

from platform_core.sdk import SDK_VERSION
from platform_core.sdk.capabilities import parse_range
from platform_core.sdk.repository_port import (
	DEFAULT_PERMITTED_ROLE,
	AggregateNotFoundError,
	OrderLine,
	RepositoryPermissionError,
	StaleAggregateVersionError,
	SupplyOrder,
	TenantMismatchError,
	require_expected_version,
)

TRIAL_ID = "ddd10"
ORDER_DOCTYPE = "DDD10 Supply Order"
LINE_DOCTYPE = "DDD10 Supply Order Line"
PERMITTED_ROLE = DEFAULT_PERMITTED_ROLE
UNPERMITTED_ROLE = "DDD10 Order Viewer"
FRAPPE_RANGE = ">=16.0.0,<17.0.0"
SDK_RANGE = ">=1.0.0,<2.0.0"
ACCEPTED_LICENSES = frozenset({"mit"})
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_OPERATORS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}


class IncompatibleTrialProfileError(ValueError):
	"""Installed version or licence is outside the supported ddd10 trial range."""


class ProductionTrialRefusedError(RuntimeError):
	"""The ddd10 trial schema is refused on production sites."""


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


def _declared_license(runtime, app_name: str) -> str | None:
	declared = runtime.get_hooks("app_license", app_name=app_name) or []
	first = declared[-1] if isinstance(declared, list) and declared else declared
	return first.strip() if isinstance(first, str) and first.strip() else None


def verify_ddd10_trial_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict:
	"""Verify installed Frappe and SDK versions, supported ranges and MIT licences."""
	runtime = _frappe(frappe_module)
	frappe_version = getattr(runtime, "__version__", None)
	frappe_license = _declared_license(runtime, "frappe")
	core_license = _declared_license(runtime, "platform_core")
	licenses_ok = all(isinstance(lic, str) and lic.lower() in ACCEPTED_LICENSES for lic in (frappe_license, core_license))
	compatible = _version_in_range(frappe_version, FRAPPE_RANGE) and _version_in_range(SDK_VERSION, SDK_RANGE) and licenses_ok
	report = {
		"trial": TRIAL_ID,
		"frappe_version": frappe_version,
		"frappe_range": FRAPPE_RANGE,
		"sdk_version": SDK_VERSION,
		"sdk_range": SDK_RANGE,
		"license": "MIT" if licenses_ok else (frappe_license or core_license or "none"),
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleTrialProfileError(f"ddd10 requires Frappe {FRAPPE_RANGE}, SDK {SDK_RANGE} and MIT licence.")
	return report


def _field(fieldname: str, label: str, fieldtype: str, description: str, **extra) -> dict:
	return {"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "description": description, **extra}


def ensure_ddd10_trial_schema(frappe_module=None) -> dict:
	"""Create isolated custom ddd10 roles and DocTypes on a trial or test site only."""
	runtime = _frappe(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	in_test = bool(getattr(getattr(runtime, "flags", None), "in_test", False)) or bool(conf.get("allow_tests"))
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError("ddd10 trial schema cannot be installed on a production site.")
	profile = verify_ddd10_trial_profile(runtime, ensure_compatible=True)
	for role_name in (PERMITTED_ROLE, UNPERMITTED_ROLE):
		if not runtime.db.exists("Role", role_name):
			runtime.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert()
	if not runtime.db.exists("DocType", LINE_DOCTYPE):
		runtime.get_doc({
			"doctype": "DocType",
			"name": LINE_DOCTYPE,
			"module": "Custom",
			"custom": 1,
			"istable": 1,
			"fields": [
				_field("sku", "SKU", "Data", "Stock code of the ordered line.", reqd=1),
				_field("quantity", "Quantity", "Int", "Positive unit count requested for the line.", reqd=1),
			],
		}).insert()
	if not runtime.db.exists("DocType", ORDER_DOCTYPE):
		runtime.get_doc({
			"doctype": "DocType",
			"name": ORDER_DOCTYPE,
			"module": "Custom",
			"custom": 1,
			"autoname": "field:record_key",
			"fields": [
				_field("record_key", "Record Key", "Data", "Tenant-scoped storage key of the supply order.", reqd=1, unique=1),
				_field("tenant_id", "Tenant ID", "Data", "Identifier of the owning tenant site.", reqd=1),
				_field("order_id", "Order ID", "Data", "Business identifier of the supply order.", reqd=1),
				_field("order_status", "Order Status", "Data", "Lifecycle state of the supply order aggregate.", reqd=1),
				_field("aggregate_version", "Aggregate Version", "Int", "Monotonic optimistic concurrency version.", reqd=1),
				_field("lines", "Lines", "Table", "Line rows owned by the supply order aggregate.", options=LINE_DOCTYPE),
			],
			"permissions": [{"role": PERMITTED_ROLE, "read": 1, "write": 1, "create": 1}],
		}).insert()
	return {**profile, "roles": [PERMITTED_ROLE, UNPERMITTED_ROLE], "doctypes": [LINE_DOCTYPE, ORDER_DOCTYPE]}


def _error_types(runtime, *names: str) -> tuple[type[BaseException], ...]:
	return tuple(
		candidate
		for name in names
		if isinstance((candidate := getattr(runtime, name, None)), type) and issubclass(candidate, BaseException)
	)


@contextmanager
def _guard_frappe_calls(runtime, order_id: str):
	not_found = _error_types(runtime, "DoesNotExistError")
	denied = _error_types(runtime, "PermissionError")
	conflicts = _error_types(runtime, "TimestampMismatchError", "DuplicateEntryError", "UniqueValidationError")
	try:
		yield
	except not_found as missing:
		raise AggregateNotFoundError(f"Supply order {order_id} was not found.") from missing
	except denied as forbidden:
		raise RepositoryPermissionError("Access was denied by Frappe.") from forbidden
	except conflicts as conflict:
		raise StaleAggregateVersionError(f"Version conflict on supply order {order_id}.") from conflict


def _to_domain(doc) -> SupplyOrder:
	lines = tuple(OrderLine(sku=str(row.get("sku")), quantity=int(row.get("quantity"))) for row in (doc.get("lines") or ()))
	return SupplyOrder(
		tenant_id=str(doc.get("tenant_id")),
		order_id=str(doc.get("order_id")),
		status=str(doc.get("order_status")),
		lines=lines,
		version=int(doc.get("aggregate_version")),
	)


class FrappeSupplyOrderRepository:
	"""Frappe Document adapter implementing SupplyOrderRepository without leaking Document."""

	def __init__(self, *, active_tenant: str | None = None) -> None:
		self._active_tenant = active_tenant

	def _authorized_tenant(self, runtime, requested_tenant: str, action: str) -> str:
		bound = self._active_tenant or getattr(getattr(runtime, "local", None), "site", None)
		if not bound or requested_tenant != bound:
			raise TenantMismatchError("Tenant does not match the active Frappe site scope.")
		if not runtime.has_permission(ORDER_DOCTYPE, action):
			raise RepositoryPermissionError(f"Missing {action} permission on {ORDER_DOCTYPE}.")
		return str(bound)

	def load_for_tenant(self, tenant_id: str, order_id: str) -> SupplyOrder:
		runtime = _frappe()
		bound_tenant = self._authorized_tenant(runtime, tenant_id, "read")
		with _guard_frappe_calls(runtime, order_id):
			doc = runtime.get_doc(ORDER_DOCTYPE, f"{bound_tenant}:{order_id}")
			doc.check_permission("read")
		if doc.get("tenant_id") != bound_tenant:
			raise TenantMismatchError("Stored record belongs to another tenant.")
		return _to_domain(doc)

	def save_order(self, order: SupplyOrder, *, expected_version: int) -> SupplyOrder:
		require_expected_version(expected_version)
		runtime = _frappe()
		bound_tenant = self._authorized_tenant(runtime, order.tenant_id, "create" if expected_version == 0 else "write")
		record_key = f"{bound_tenant}:{order.order_id}"
		serialized_lines = [{"sku": line.sku, "quantity": line.quantity} for line in order.lines]
		if expected_version == 0:
			if runtime.db.exists(ORDER_DOCTYPE, record_key):
				raise StaleAggregateVersionError(f"Supply order {order.order_id} already exists.")
			doc = runtime.get_doc({
				"doctype": ORDER_DOCTYPE,
				"record_key": record_key,
				"tenant_id": bound_tenant,
				"order_id": order.order_id,
				"order_status": order.status,
				"aggregate_version": 1,
				"lines": serialized_lines,
			})
			with _guard_frappe_calls(runtime, order.order_id):
				doc.insert()
			return _to_domain(doc)
		with _guard_frappe_calls(runtime, order.order_id):
			doc = runtime.get_doc(ORDER_DOCTYPE, record_key, for_update=True)
			doc.check_permission("write")
		if doc.get("tenant_id") != bound_tenant:
			raise TenantMismatchError("Stored record belongs to another tenant.")
		stored_version = int(doc.get("aggregate_version"))
		if stored_version != expected_version:
			raise StaleAggregateVersionError(f"Expected version {expected_version}, found {stored_version}.")
		doc.set("order_status", order.status)
		doc.set("aggregate_version", expected_version + 1)
		doc.set("lines", [])
		for row in serialized_lines:
			doc.append("lines", row)
		with _guard_frappe_calls(runtime, order.order_id):
			doc.save()
		return _to_domain(doc)
