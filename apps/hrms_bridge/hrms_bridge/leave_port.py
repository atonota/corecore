# SPDX-License-Identifier: MIT
"""CC-P671 (HYB-HR04): domain port, snapshots, service and fake provider for leave approval."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

TRIAL_ID = "hr04"
LEAVE_ALLOCATION_DOCTYPE = "Leave Allocation"
LEAVE_APPLICATION_DOCTYPE = "Leave Application"
APPROVER_ROLES = frozenset({"Leave Approver", "HR User", "HR Manager"})
ALLOCATOR_ROLES = frozenset({"HR User", "HR Manager"})
READER_ROLES = frozenset({"Employee", "Leave Approver", "HR User", "HR Manager"})


class LeaveDomainError(Exception):
	"""Base error raised by the leave balance and approval domain port."""


class InsufficientLeaveBalanceError(LeaveDomainError):
	"""Requested or approved leave exceeds the remaining allocated leave balance."""


class UnauthorizedLeaveApprovalError(LeaveDomainError):
	"""Caller lacks role, permlevel-1 status right, human session or second-person separation."""


class LeaveVersionConflictError(LeaveDomainError):
	"""Leave Application changed after the caller read it, or is not in the expected state."""


class TenantScopeError(LeaveDomainError):
	"""Requested tenant does not match the active site scope."""


class LeaveRecordNotFoundError(LeaveDomainError):
	"""Requested Leave Application does not exist in the active tenant."""


@dataclass(frozen=True, slots=True)
class LeaveBalance:
	"""Immutable leave balance snapshot for one employee, leave type and date on one tenant."""

	tenant_id: str
	employee: str
	leave_type: str
	as_of: str
	allocated: float
	taken: float
	pending: float
	remaining: float


@dataclass(frozen=True, slots=True)
class LeaveRequest:
	"""Immutable snapshot of one Leave Application record without upstream Document classes."""

	tenant_id: str
	name: str
	employee: str
	leave_type: str
	from_date: str
	to_date: str
	days: float
	status: str
	docstatus: int
	version: str
	leave_approver: str | None = None


@runtime_checkable
class LeaveApprovalPort(Protocol):
	"""Requirement-specific port connecting leave balance to the leave approval lifecycle."""

	def read_balance(self, tenant_id: str, employee: str, leave_type: str, as_of: str) -> LeaveBalance:
		"""Read allocated, taken, pending and remaining leave balance for `employee` on `as_of`."""
		...

	def allocate(
		self, tenant_id: str, employee: str, leave_type: str, from_date: str, to_date: str, days: float
	) -> str:
		"""Create and submit a Leave Allocation for `employee` and return its identifier."""
		...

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
		"""Open a draft Leave Application after verifying available balance."""
		...

	def get_application(self, tenant_id: str, name: str) -> LeaveRequest:
		"""Load one Leave Application snapshot in `tenant_id`."""
		...

	def approve(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Approve and submit an Open Leave Application, deducting its days from remaining balance."""
		...

	def cancel(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Cancel an Approved Leave Application, restoring its days to remaining balance."""
		...


class LeaveApprovalService:
	"""Domain service orchestrating leave allocation, application, approval and cancellation."""

	def __init__(self, port: LeaveApprovalPort) -> None:
		self.port = port

	def read_balance(self, tenant_id: str, employee: str, leave_type: str, as_of: str) -> LeaveBalance:
		"""Return the current leave balance and approved leave impact."""
		return self.port.read_balance(tenant_id, employee, leave_type, as_of)

	def allocate_leave(
		self, tenant_id: str, employee: str, leave_type: str, from_date: str, to_date: str, days: float
	) -> str:
		"""Submit a positive leave allocation for `employee`."""
		if days <= 0:
			raise InsufficientLeaveBalanceError("Allocated leave days must be positive.")
		return self.port.allocate(tenant_id, employee, leave_type, from_date, to_date, days)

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
		"""Open a draft Leave Application for `[from_date, to_date]`."""
		return self.port.open_application(
			tenant_id, employee, leave_type, from_date, to_date, reason=reason, leave_approver=leave_approver
		)

	def get_application(self, tenant_id: str, name: str) -> LeaveRequest:
		"""Return one Leave Application snapshot."""
		return self.port.get_application(tenant_id, name)

	def approve_application(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Approve an Open Leave Application at `expected_version`."""
		return self.port.approve(tenant_id, name, expected_version=expected_version)

	def cancel_application(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Cancel an Approved Leave Application at `expected_version` and restore balance."""
		return self.port.cancel(tenant_id, name, expected_version=expected_version)


def inclusive_days(from_date: str, to_date: str) -> float:
	"""Return inclusive calendar day count between two ISO dates."""
	start = datetime.date.fromisoformat(from_date)
	end = datetime.date.fromisoformat(to_date)
	if end < start:
		raise LeaveDomainError("to_date cannot be before from_date.")
	return float((end - start).days + 1)


class FakeTenantLeaveStore:
	"""In-memory multi-tenant state used only by `FakeLeaveApprovalProvider` in unit tests."""

	def __init__(self, employee_users: dict[str, dict[str, str]] | None = None) -> None:
		self.employee_users = {tenant: dict(mapping) for tenant, mapping in (employee_users or {}).items()}
		self.allocations: dict[str, list[tuple[str, str, str, str, float]]] = {}
		self.applications: dict[str, dict[str, tuple[LeaveRequest, str]]] = {}
		self.sequence = 0

	def next_name(self, prefix: str) -> str:
		"""Return the next deterministic record identifier."""
		self.sequence += 1
		return f"{prefix}-{self.sequence:04d}"


class FakeLeaveApprovalProvider:
	"""Fake `LeaveApprovalPort` provider for domain port contract verification without Frappe."""

	def __init__(
		self, store: FakeTenantLeaveStore, *, active_tenant: str, user: str, roles: tuple[str, ...]
	) -> None:
		self._store = store
		self._active_tenant = active_tenant
		self._user = user
		self._roles = frozenset(roles)

	def _check_scope(self, tenant_id: str, allowed_roles: frozenset[str]) -> None:
		if tenant_id != self._active_tenant:
			raise TenantScopeError("Tenant does not match the active site scope.")
		if not (self._roles & allowed_roles):
			raise UnauthorizedLeaveApprovalError("Role is not permitted for this leave action.")

	def read_balance(self, tenant_id: str, employee: str, leave_type: str, as_of: str) -> LeaveBalance:
		"""Compute leave balance from in-memory allocations and applications of `tenant_id`."""
		self._check_scope(tenant_id, READER_ROLES)
		allocated = sum(
			days
			for emp, kind, start, end, days in self._store.allocations.get(tenant_id, ())
			if emp == employee and kind == leave_type and start <= as_of <= end
		)
		records = [req for req, _owner in self._store.applications.get(tenant_id, {}).values() if req.employee == employee and req.leave_type == leave_type]
		taken = sum(req.days for req in records if req.status == "Approved" and req.docstatus == 1)
		pending = sum(req.days for req in records if req.status == "Open" and req.docstatus == 0)
		return LeaveBalance(tenant_id, employee, leave_type, as_of, float(allocated), float(taken), float(pending), float(allocated - taken))

	def allocate(
		self, tenant_id: str, employee: str, leave_type: str, from_date: str, to_date: str, days: float
	) -> str:
		"""Record a submitted Leave Allocation in `tenant_id`."""
		self._check_scope(tenant_id, ALLOCATOR_ROLES)
		inclusive_days(from_date, to_date)
		self._store.allocations.setdefault(tenant_id, []).append((employee, leave_type, from_date, to_date, float(days)))
		return self._store.next_name("HR-LAL")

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
		"""Open a draft Leave Application if remaining balance covers the requested span."""
		self._check_scope(tenant_id, READER_ROLES)
		days = inclusive_days(from_date, to_date)
		if self.read_balance(tenant_id, employee, leave_type, from_date).remaining < days:
			raise InsufficientLeaveBalanceError("Insufficient leave balance.")
		name = self._store.next_name("HR-LAP")
		request = LeaveRequest(tenant_id, name, employee, leave_type, from_date, to_date, days, "Open", 0, "1", leave_approver)
		self._store.applications.setdefault(tenant_id, {})[name] = (request, self._user)
		return request

	def get_application(self, tenant_id: str, name: str) -> LeaveRequest:
		"""Return one stored Leave Application snapshot."""
		self._check_scope(tenant_id, READER_ROLES)
		stored = self._store.applications.get(tenant_id, {}).get(name)
		if stored is None:
			raise LeaveRecordNotFoundError(name)
		return stored[0]

	def _load_for_decision(
		self, tenant_id: str, name: str, *, expected_version: str, expected_status: str, expected_docstatus: int
	) -> tuple[LeaveRequest, str]:
		self._check_scope(tenant_id, APPROVER_ROLES)
		stored = self._store.applications.get(tenant_id, {}).get(name)
		if stored is None:
			raise LeaveRecordNotFoundError(name)
		request, owner = stored
		emp_user = self._store.employee_users.get(tenant_id, {}).get(request.employee)
		if self._user in {owner, emp_user}:
			raise UnauthorizedLeaveApprovalError("Self-approval for leaves is not allowed.")
		if expected_status == "Open" and request.leave_approver and self._user != request.leave_approver and "HR Manager" not in self._roles:
			raise UnauthorizedLeaveApprovalError("Only the assigned leave approver or HR Manager may approve.")
		if request.version != str(expected_version) or request.docstatus != expected_docstatus or request.status != expected_status:
			raise LeaveVersionConflictError("Leave Application version or state changed.")
		return request, owner

	def approve(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Approve an Open Leave Application after role, self-approval, version and balance checks."""
		request, owner = self._load_for_decision(
			tenant_id, name, expected_version=expected_version, expected_status="Open", expected_docstatus=0
		)
		if self.read_balance(tenant_id, request.employee, request.leave_type, request.from_date).remaining < request.days:
			raise InsufficientLeaveBalanceError("Insufficient leave balance.")
		approved = replace(request, status="Approved", docstatus=1, version=str(int(request.version) + 1))
		self._store.applications[tenant_id][name] = (approved, owner)
		return approved

	def cancel(self, tenant_id: str, name: str, *, expected_version: str) -> LeaveRequest:
		"""Cancel an Approved Leave Application and restore its days to remaining balance."""
		request, owner = self._load_for_decision(
			tenant_id, name, expected_version=expected_version, expected_status="Approved", expected_docstatus=1
		)
		cancelled = replace(request, status="Cancelled", docstatus=2, version=str(int(request.version) + 1))
		self._store.applications[tenant_id][name] = (cancelled, owner)
		return cancelled
