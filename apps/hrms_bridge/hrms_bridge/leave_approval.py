# SPDX-License-Identifier: MIT
"""CC-P671 (HYB-HR04): Frappe HR (`hrms` 16) leave balance and approval adapter.

HRMS remains the single owner of `Leave Allocation`, `Leave Application` and `Leave Ledger Entry`.
The adapter calls HRMS's ready `get_leave_details` (`leave_application.py:1009`) and
`get_leave_balance_on` (`leave_application.py:1056`) plus standard Frappe `Document` methods,
adding only the four gaps proven in `hrms` 16.62.0 (`e1cfb4c1`):

1. `status` has `permlevel: 1` (`leave_application.json:204`), which Python `Document` assignments
   do not enforce automatically; permlevel-1 write and `submit` rights are checked before mutation.
2. `validate_for_self_approval` (`leave_application.py:934-945`) skips when `HR Settings` leaves
   `prevent_self_leave_approval` off or when a Workflow exists; self-approval and non-assigned
   approvers (except `HR Manager`) are always refused here.
3. Available consumption balance is re-verified before setting `status = "Approved"`, so an
   insufficient-balance error never mutates the draft record.
4. Optimistic `expected_version`, active tenant scope, compatible `hr04` profile and human-session
   gate (`platform_core.ai.access.require_human`) guard every write. `suggest_leave_decision`
   sends only anonymized numbers to `platform_core.model_gateway.api.complete` and writes nothing.
"""

from __future__ import annotations

import json

from hrms_bridge.leave_port import (
	ALLOCATOR_ROLES,
	APPROVER_ROLES,
	LEAVE_ALLOCATION_DOCTYPE,
	LEAVE_APPLICATION_DOCTYPE,
	TRIAL_ID,
	InsufficientLeaveBalanceError,
	LeaveApprovalService,
	LeaveBalance,
	LeaveDomainError,
	LeaveRecordNotFoundError,
	LeaveRequest,
	LeaveVersionConflictError,
	TenantScopeError,
	UnauthorizedLeaveApprovalError,
	inclusive_days,
)
from hrms_bridge.profile import IncompatibleProfileError, _site_app_open, site_profile

CONTEXT = "hrms_bridge.leave_approval"
LEAVE_DETAILS_API = "hrms.hr.doctype.leave_application.leave_application.get_leave_details"
LEAVE_BALANCE_API = "hrms.hr.doctype.leave_application.leave_application.get_leave_balance_on"
REQUIRED_DOCTYPES = (LEAVE_ALLOCATION_DOCTYPE, LEAVE_APPLICATION_DOCTYPE)
SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["decision", "summary"],
	"properties": {
		"decision": {"type": "string", "enum": ["approve", "reject"]},
		"summary": {"type": "string", "maxLength": 280},
	},
}


class ProductionTrialRefusedError(RuntimeError):
	"""The isolated `hr04` trial check is refused on live or production sites."""


def _runtime(explicit=None):
	if explicit is not None:
		return explicit
	import frappe

	return frappe


def verify_hr04_trial_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict:
	"""Verify installed `hrms` and `erpnext` version-16 ranges, GPL-3.0 licences and HR04 DocTypes."""
	runtime = _runtime(frappe_module)
	profile = site_profile()
	report = profile.ensure_compatible() if ensure_compatible else profile.check()
	app_open = _site_app_open("hrms")
	doctypes_present = all(bool(runtime.db.exists("DocType", dt)) for dt in REQUIRED_DOCTYPES)
	compatible = bool(report["compatible"] and app_open and doctypes_present)
	if ensure_compatible and not compatible:
		raise IncompatibleProfileError(
			runtime._("The HR04 leave profile requires an open HRMS app and Leave Allocation/Application DocTypes.", context=CONTEXT)
		)
	return {"trial": TRIAL_ID, **report, "app_open": app_open, "doctypes_present": doctypes_present, "compatible": compatible}


def ensure_hr04_trial_profile(frappe_module=None) -> dict:
	"""Verify the isolated `hr04` trial profile and refuse execution on production sites."""
	runtime = _runtime(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	in_test = bool(getattr(getattr(runtime, "flags", None), "in_test", False)) or bool(conf.get("allow_tests"))
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError(
			runtime._("The hr04 trial profile cannot be enabled on a production site.", context=CONTEXT)
		)
	return verify_hr04_trial_profile(runtime, ensure_compatible=True)


def _error_types(runtime, *names: str) -> tuple[type[BaseException], ...]:
	return tuple(
		candidate
		for name in names
		if isinstance((candidate := getattr(runtime, name, None)), type) and issubclass(candidate, BaseException)
	)


def _to_request(tenant_id: str, doc) -> LeaveRequest:
	from_date = str(doc.get("from_date"))
	to_date = str(doc.get("to_date"))
	raw_days = doc.get("total_leave_days")
	days = float(raw_days) if raw_days is not None else inclusive_days(from_date, to_date)
	approver = doc.get("leave_approver")
	return LeaveRequest(
		tenant_id=tenant_id,
		name=str(doc.get("name")),
		employee=str(doc.get("employee")),
		leave_type=str(doc.get("leave_type")),
		from_date=from_date,
		to_date=to_date,
		days=days,
		status=str(doc.get("status") or "Open"),
		docstatus=int(doc.get("docstatus") or 0),
		version=str(doc.modified),
		leave_approver=str(approver) if approver else None,
	)


class HrmsLeaveApprovalAdapter:
	"""Frappe/HRMS 16 adapter implementing `LeaveApprovalPort` without leaking `Document`."""

	def __init__(self, *, active_tenant: str | None = None, frappe_module=None) -> None:
		self._active_tenant = active_tenant
		self._frappe_module = frappe_module

	def _bound_runtime(self, requested_tenant: str):
		runtime = _runtime(self._frappe_module)
		bound = self._active_tenant or getattr(getattr(runtime, "local", None), "site", None)
		if not bound or requested_tenant != bound:
			raise TenantScopeError(runtime._("Tenant does not match the active site scope.", context=CONTEXT))
		verify_hr04_trial_profile(runtime, ensure_compatible=True)
		user = getattr(getattr(runtime, "session", None), "user", None)
		if not isinstance(user, str) or not user or user == "Guest":
			raise UnauthorizedLeaveApprovalError(runtime._("Sign-in is required for leave operations.", context=CONTEXT))
		return runtime, str(bound), user

	def _require_human_session(self, runtime, tool_name: str) -> None:
		from platform_core.ai import access

		denied = _error_types(runtime, "PermissionError") + (PermissionError,)
		try:
			access.require_human("call", tool=tool_name)
		except denied as forbidden:
			raise UnauthorizedLeaveApprovalError(
				runtime._("A human session is required to change leave records.", context=CONTEXT)
			) from forbidden

	def _load_doc(self, runtime, name: str):
		not_found = _error_types(runtime, "DoesNotExistError") + (LookupError,)
		denied = _error_types(runtime, "PermissionError") + (PermissionError,)
		try:
			doc = runtime.get_doc(LEAVE_APPLICATION_DOCTYPE, name)
			doc.check_permission("read")
		except not_found as missing:
			raise LeaveRecordNotFoundError(name) from missing
		except denied as forbidden:
			raise UnauthorizedLeaveApprovalError(
				runtime._("You do not have permission to read this Leave Application.", context=CONTEXT)
			) from forbidden
		return doc

	def read_balance(self, tenant_id: str, employee: str, leave_type: str, as_of: str) -> LeaveBalance:
		"""Read leave allocation, approved usage, pending leaves and remaining balance from HRMS."""
		runtime, bound, _user = self._bound_runtime(tenant_id)
		if not (runtime.has_permission(LEAVE_ALLOCATION_DOCTYPE, "read") and runtime.has_permission(LEAVE_APPLICATION_DOCTYPE, "read")):
			raise UnauthorizedLeaveApprovalError(
				runtime._("You do not have permission to read leave balances.", context=CONTEXT)
			)
		details = runtime.get_attr(LEAVE_DETAILS_API)(employee, as_of)
		summary = (details.get("leave_allocation") or {}).get(leave_type) or {}
		return LeaveBalance(
			tenant_id=bound,
			employee=employee,
			leave_type=leave_type,
			as_of=as_of,
			allocated=float(summary.get("total_leaves") or 0.0),
			taken=float(summary.get("leaves_taken") or 0.0),
			pending=float(summary.get("leaves_pending_approval") or 0.0),
			remaining=float(summary.get("remaining_leaves") or 0.0),
		)

	def allocate(
		self, tenant_id: str, employee: str, leave_type: str, from_date: str, to_date: str, days: float
	) -> str:
		"""Insert and submit an HRMS `Leave Allocation` document."""
		runtime, _bound, user = self._bound_runtime(tenant_id)
		self._require_human_session(runtime, "hrms_bridge.allocate_leave")
		roles = set(runtime.get_roles(user) or ())
		if not (
			roles & ALLOCATOR_ROLES
			and runtime.has_permission(LEAVE_ALLOCATION_DOCTYPE, "create")
			and runtime.has_permission(LEAVE_ALLOCATION_DOCTYPE, "submit")
		):
			raise UnauthorizedLeaveApprovalError(
				runtime._("You do not have permission to allocate leaves.", context=CONTEXT)
			)
		inclusive_days(from_date, to_date)
		doc = runtime.get_doc({
			"doctype": LEAVE_ALLOCATION_DOCTYPE,
			"employee": employee,
			"leave_type": leave_type,
			"from_date": from_date,
			"to_date": to_date,
			"new_leaves_allocated": float(days),
		})
		doc.insert()
		doc.submit()
		return str(doc.get("name"))

	def open_application(
		self,
		tenant_id: str,
		employee: str,
		leave_type: str,
		from_date: str,
		to_date: str,
		*,
		reason: str = "",
		leave_approver: str | None = None,
	) -> LeaveRequest:
		"""Open an HRMS `Leave Application` draft; insufficient balance raises without saving."""
		runtime, bound, _user = self._bound_runtime(tenant_id)
		self._require_human_session(runtime, "hrms_bridge.open_leave_application")
		if not runtime.has_permission(LEAVE_APPLICATION_DOCTYPE, "create"):
			raise UnauthorizedLeaveApprovalError(
				runtime._("You do not have permission to create a Leave Application.", context=CONTEXT)
			)
		inclusive_days(from_date, to_date)
		doc = runtime.get_doc({
			"doctype": LEAVE_APPLICATION_DOCTYPE,
			"employee": employee,
			"leave_type": leave_type,
			"from_date": from_date,
			"to_date": to_date,
			"status": "Open",
			"description": reason,
			"leave_approver": leave_approver,
		})
		validation_errors = _error_types(runtime, "InsufficientLeaveBalanceError", "ValidationError") + (ValueError,)
		try:
			doc.insert()
		except validation_errors as invalid:
			if "insufficient" in str(invalid).lower() or type(invalid).__name__ == "InsufficientLeaveBalanceError":
				raise InsufficientLeaveBalanceError(str(invalid)) from invalid
			raise LeaveDomainError(str(invalid)) from invalid
		return _to_request(bound, doc)

	def get_application(self, tenant_id: str, name: str) -> LeaveRequest:
		"""Read one `Leave Application` snapshot in `tenant_id`."""
		runtime, bound, _user = self._bound_runtime(tenant_id)
		return _to_request(bound, self._load_doc(runtime, name))

	def _check_approver_rights(self, runtime, doc, user: str, *, for_cancel: bool = False) -> None:
		denied = _error_types(runtime, "PermissionError") + (PermissionError,)
		roles = set(runtime.get_roles(user) or ())
		if not (roles & APPROVER_ROLES):
			raise UnauthorizedLeaveApprovalError(
				runtime._("Only an authorized leave approver may change approval state.", context=CONTEXT)
			)
		try:
			if for_cancel:
				doc.check_permission("cancel")
			else:
				doc.check_permission("write")
				doc.check_permission("submit")
		except denied as forbidden:
			raise UnauthorizedLeaveApprovalError(
				runtime._("Missing document permission for leave approval change.", context=CONTEXT)
			) from forbidden
		permlevel_check = getattr(doc, "has_permlevel_access_to", None)
		if not for_cancel and callable(permlevel_check) and not permlevel_check("status", "write"):
			raise UnauthorizedLeaveApprovalError(
				runtime._("Missing level-1 write permission on Leave Application status.", context=CONTEXT)
			)
		employee_user = runtime.db.get_value("Employee", doc.get("employee"), "user_id")
		if user in {doc.get("owner"), employee_user}:
			raise UnauthorizedLeaveApprovalError(
				runtime._("Self-approval for leaves is not allowed.", context=CONTEXT)
			)
		assigned = doc.get("leave_approver")
		if not for_cancel and assigned and user != assigned and "HR Manager" not in roles:
			raise UnauthorizedLeaveApprovalError(
				runtime._("Only the assigned leave approver or HR Manager may approve.", context=CONTEXT)
			)

	def approve(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Approve and submit an Open `Leave Application` without mutating it on failure."""
		runtime, bound, user = self._bound_runtime(tenant_id)
		self._require_human_session(runtime, "hrms_bridge.approve_leave")
		doc = self._load_doc(runtime, name)
		self._check_approver_rights(runtime, doc, user, for_cancel=False)
		if str(expected_version) != str(doc.modified) or int(doc.get("docstatus") or 0) != 0 or doc.get("status") != "Open":
			raise LeaveVersionConflictError(
				runtime._("The Leave Application changed after it was opened.", context=CONTEXT)
			)
		if not runtime.db.get_value("Leave Type", doc.get("leave_type"), "is_lwp"):
			balance_info = runtime.get_attr(LEAVE_BALANCE_API)(
				doc.get("employee"),
				doc.get("leave_type"),
				doc.get("from_date"),
				to_date=doc.get("to_date"),
				consider_all_leaves_in_the_allocation_period=True,
				for_consumption=True,
				leave_application=name,
			)
			consumable = float((balance_info or {}).get("leave_balance_for_consumption") or 0.0)
			requested = float(doc.get("total_leave_days") or inclusive_days(str(doc.get("from_date")), str(doc.get("to_date"))))
			if consumable < requested or consumable <= 0:
				raise InsufficientLeaveBalanceError(
					runtime._("Insufficient leave balance to approve this Leave Application.", context=CONTEXT)
				)
		doc.set("status", "Approved")
		doc.submit()
		return _to_request(bound, doc)

	def cancel(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Cancel an Approved `Leave Application`, reversing its ledger entry to restore balance."""
		runtime, bound, user = self._bound_runtime(tenant_id)
		self._require_human_session(runtime, "hrms_bridge.cancel_leave")
		doc = self._load_doc(runtime, name)
		self._check_approver_rights(runtime, doc, user, for_cancel=True)
		if str(expected_version) != str(doc.modified) or int(doc.get("docstatus") or 0) != 1 or doc.get("status") != "Approved":
			raise LeaveVersionConflictError(
				runtime._("Only an Approved Leave Application at the expected version can be cancelled.", context=CONTEXT)
			)
		doc.cancel()
		return _to_request(bound, doc)


def site_leave_service(*, active_tenant: str | None = None, frappe_module=None) -> LeaveApprovalService:
	"""Build the production `LeaveApprovalService` backed by `HrmsLeaveApprovalAdapter`."""
	return LeaveApprovalService(HrmsLeaveApprovalAdapter(active_tenant=active_tenant, frappe_module=frappe_module))


def suggest_leave_decision(
	tenant_id: str, application_name: str, route: str = "hr_leave", *, frappe_module=None
) -> dict:
	"""Propose a read-only leave approval decision via the model gateway without sharing personal data."""
	from platform_core.model_gateway import api

	adapter = HrmsLeaveApprovalAdapter(frappe_module=frappe_module)
	request = adapter.get_application(tenant_id, application_name)
	balance = adapter.read_balance(tenant_id, request.employee, request.leave_type, request.from_date)
	sufficient = balance.remaining >= request.days
	anonymized_facts = {
		"from_date": request.from_date,
		"to_date": request.to_date,
		"requested_days": request.days,
		"allocated_days": balance.allocated,
		"remaining_days": balance.remaining,
		"sufficient_balance": sufficient,
	}
	messages = [
		{"role": "system", "content": "Recommend approve or reject for the anonymized leave balance facts."},
		{"role": "user", "content": json.dumps(anonymized_facts)},
	]
	answer = json.loads(api.complete(route, messages, schema=SUGGESTION_SCHEMA, limit=256)["text"])
	decision = "reject" if not sufficient else ("approve" if answer.get("decision") == "approve" else "reject")
	return {
		"decision": decision,
		"summary": str(answer.get("summary") or ""),
		"requested_days": request.days,
		"remaining_days": balance.remaining,
		"sufficient_balance": sufficient,
		"site": tenant_id,
		"version": request.version,
		"needs_human_approval": True,
	}
