# SPDX-License-Identifier: MIT
"""CC-P671 (Utopia HYB-HR04): connect leave balance to the HRMS approval flow.

Expected behaviour from HYB-HR04 and upstream HRMS 16.62.0 (`e1cfb4c1`):
- Acceptance A: read approved leave impact across `Leave Allocation` and `Leave Application`;
  cancelling an approved application restores the remaining balance.
- Acceptance B and boundary: insufficient balance and unauthorized approval leave records unchanged.
- Trial profile `hr04`: two isolated tenants, permitted and unpermitted roles, installed version,
  supported range (`>=16.0.0,<17.0.0`) and `GPL-3.0` licence verified; refused on production.
- AI contract: `suggest_leave_decision` shares no personal data and writes nothing; when the model
  is down only the AI suggestion fails while manual allocation, approval and cancellation proceed.
"""

from __future__ import annotations

import ast
import copy
import datetime
import importlib
import json
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
BRIDGE_APP = REPO / "apps" / "hrms_bridge"
if str(BRIDGE_APP) not in sys.path:
	sys.path.insert(0, str(BRIDGE_APP))

import platform_core.ai  # noqa: E402
import platform_core.model_gateway  # noqa: E402
from platform_core.sdk import Registry  # noqa: E402

from hrms_bridge import leave_port  # noqa: E402
from hrms_bridge.leave_approval import (  # noqa: E402
	HrmsLeaveApprovalAdapter,
	ProductionTrialRefusedError,
	ensure_hr04_trial_profile,
	site_leave_service,
	suggest_leave_decision,
	verify_hr04_trial_profile,
)
from hrms_bridge.leave_port import (  # noqa: E402
	FakeLeaveApprovalProvider,
	FakeTenantLeaveStore,
	InsufficientLeaveBalanceError,
	LeaveApprovalPort,
	LeaveApprovalService,
	LeaveBalance,
	LeaveRecordNotFoundError,
	LeaveVersionConflictError,
	TenantScopeError,
	UnauthorizedLeaveApprovalError,
)
from hrms_bridge.profile import IncompatibleProfileError  # noqa: E402

GPL = "GNU General Public License (v3)"
TENANT_A = "hr04-a.localhost"
TENANT_B = "hr04-b.localhost"
LEAVE_TYPE = "Annual Leave"
EMP_ONE = "HR-EMP-0001"
EMP_TWO = "HR-EMP-0002"
EMP_ONE_USER = "ayse.yilmaz@hr04.example.test"
EMP_TWO_USER = "mehmet.kaya@hr04.example.test"
APPROVER_USER = "lead.approver@hr04.example.test"
OTHER_APPROVER = "second.approver@hr04.example.test"
VIEWER_USER = "viewer.role@hr04.example.test"


def _days_inclusive(from_date: str, to_date: str) -> float:
	start = datetime.date.fromisoformat(from_date)
	end = datetime.date.fromisoformat(to_date)
	return float((end - start).days + 1)


class LeaveApprovalContractChecks:
	"""Shared contract suite executed against both the fake domain port and the HRMS trial profile."""

	def service_as(self, tenant_id: str, actor_key: str) -> LeaveApprovalService:
		raise NotImplementedError

	def test_cc_p671_a_approved_leave_reduces_balance_and_cancel_restores_it(self) -> None:
		hr_actor = self.service_as(TENANT_A, "approver")
		self.assertIsInstance(hr_actor.port, LeaveApprovalPort)
		allocation_name = hr_actor.allocate_leave(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-01-01", "2027-12-31", 10.0)
		self.assertTrue(bool(allocation_name))

		initial = hr_actor.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-03-10")
		self.assertEqual(initial, LeaveBalance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-03-10", 10.0, 0.0, 0.0, 10.0))

		employee_actor = self.service_as(TENANT_A, "employee_one")
		draft = employee_actor.open_application(
			TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-03-10", "2027-03-12",
			reason="Family medical appointment", leave_approver=APPROVER_USER,
		)
		self.assertEqual((draft.status, draft.docstatus, draft.days), ("Open", 0, 3.0))

		while_pending = hr_actor.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-03-10")
		self.assertEqual((while_pending.allocated, while_pending.taken, while_pending.pending, while_pending.remaining), (10.0, 0.0, 3.0, 10.0))

		approved = hr_actor.approve_application(TENANT_A, draft.name, expected_version=draft.version)
		self.assertEqual((approved.status, approved.docstatus), ("Approved", 1))
		self.assertNotEqual(approved.version, draft.version)

		after_approval = hr_actor.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-03-10")
		self.assertEqual((after_approval.allocated, after_approval.taken, after_approval.pending, after_approval.remaining), (10.0, 3.0, 0.0, 7.0))

		cancelled = hr_actor.cancel_application(TENANT_A, draft.name, expected_version=approved.version)
		self.assertEqual((cancelled.status, cancelled.docstatus), ("Cancelled", 2))

		restored = hr_actor.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-03-10")
		self.assertEqual((restored.allocated, restored.taken, restored.pending, restored.remaining), (10.0, 0.0, 0.0, 10.0))

	def test_cc_p671_b_insufficient_balance_and_unauthorized_approval_leave_records_unchanged(self) -> None:
		approver_a = self.service_as(TENANT_A, "approver")
		approver_b = self.service_as(TENANT_B, "approver")
		approver_a.allocate_leave(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-01-01", "2027-12-31", 4.0)
		approver_a.allocate_leave(TENANT_A, EMP_TWO, LEAVE_TYPE, "2027-01-01", "2027-12-31", 4.0)
		approver_b.allocate_leave(TENANT_B, EMP_ONE, LEAVE_TYPE, "2027-01-01", "2027-12-31", 9.0)

		with self.assertRaises(TenantScopeError):
			approver_b.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-04-01")
		self.assertEqual(approver_b.read_balance(TENANT_B, EMP_ONE, LEAVE_TYPE, "2027-04-01").remaining, 9.0)

		employee_one = self.service_as(TENANT_A, "employee_one")
		with self.assertRaises(InsufficientLeaveBalanceError):
			employee_one.open_application(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-04-05", "2027-04-10", leave_approver=APPROVER_USER)
		self.assertEqual(approver_a.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-04-05").pending, 0.0)

		first = employee_one.open_application(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-04-05", "2027-04-07", leave_approver=APPROVER_USER)
		second = employee_one.open_application(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-05-03", "2027-05-05", leave_approver=APPROVER_USER)

		for unauthorized_key in ("viewer", "employee_one", "other_approver"):
			with self.subTest(actor=unauthorized_key), self.assertRaises(UnauthorizedLeaveApprovalError):
				self.service_as(TENANT_A, unauthorized_key).approve_application(TENANT_A, first.name, expected_version=first.version)
			unchanged = approver_a.get_application(TENANT_A, first.name)
			self.assertEqual((unchanged.status, unchanged.docstatus, unchanged.version), ("Open", 0, first.version))

		self_approver_emp = self.service_as(TENANT_A, "self_approver")
		own_draft = self_approver_emp.open_application(TENANT_A, EMP_TWO, LEAVE_TYPE, "2027-06-01", "2027-06-02")
		with self.assertRaises(UnauthorizedLeaveApprovalError):
			self_approver_emp.approve_application(TENANT_A, own_draft.name, expected_version=own_draft.version)
		self.assertEqual(approver_a.get_application(TENANT_A, own_draft.name).status, "Open")

		approver_a.approve_application(TENANT_A, first.name, expected_version=first.version)
		self.assertEqual(approver_a.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-05-03").remaining, 1.0)

		with self.assertRaises(InsufficientLeaveBalanceError):
			approver_a.approve_application(TENANT_A, second.name, expected_version=second.version)
		still_open = approver_a.get_application(TENANT_A, second.name)
		self.assertEqual((still_open.status, still_open.docstatus, still_open.version), ("Open", 0, second.version))
		self.assertEqual(approver_a.read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-05-03").remaining, 1.0)

		with self.assertRaises(LeaveVersionConflictError):
			approver_a.cancel_application(TENANT_A, first.name, expected_version=first.version)
		self.assertEqual(approver_a.get_application(TENANT_A, first.name).status, "Approved")
		with self.assertRaises(LeaveRecordNotFoundError):
			approver_a.get_application(TENANT_A, "HR-LAP-MISSING")


class _FrappeProxy(types.ModuleType):
	"""Forwards `frappe` attribute lookups to the currently active `_HrmsTenantSite` namespace."""

	def __init__(self, target: SimpleNamespace) -> None:
		super().__init__("frappe")
		self._target = target

	def __getattr__(self, name: str):
		return getattr(self._target, name)


def _actor_profile(actor_key: str) -> tuple[str, tuple[str, ...]]:
	profiles = {
		"approver": (APPROVER_USER, ("Employee", "Leave Approver", "HR User")),
		"other_approver": (OTHER_APPROVER, ("Employee", "Leave Approver")),
		"employee_one": (EMP_ONE_USER, ("Employee",)),
		"self_approver": (EMP_TWO_USER, ("Employee", "Leave Approver")),
		"viewer": (VIEWER_USER, ("HR04 Viewer",)),
	}
	return profiles[actor_key]


class FakeProviderLeaveContractTest(LeaveApprovalContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.store = FakeTenantLeaveStore(
			employee_users={
				TENANT_A: {EMP_ONE: EMP_ONE_USER, EMP_TWO: EMP_TWO_USER},
				TENANT_B: {EMP_ONE: EMP_ONE_USER},
			}
		)

	def service_as(self, tenant_id: str, actor_key: str) -> LeaveApprovalService:
		user, roles = _actor_profile(actor_key)
		return LeaveApprovalService(FakeLeaveApprovalProvider(self.store, active_tenant=tenant_id, user=user, roles=roles))


class _HrmsStandInDoc:
	"""Stand-in matching Frappe Document + HRMS 16.62.0 (`e1cfb4c1`) Leave Allocation and Leave Application."""

	def __init__(self, site: _HrmsTenantSite, fields: dict) -> None:
		self._site = site
		self._fields = copy.deepcopy(fields)
		self.doctype = fields["doctype"]

	@property
	def modified(self) -> str:
		return str(self._fields.get("modified") or "1")

	def get(self, key: str, default=None):
		return self._fields.get(key, default)

	def set(self, key: str, field_value) -> None:
		self._fields[key] = copy.deepcopy(field_value)

	def check_permission(self, permtype: str = "read") -> None:
		if not self._site.has_permission(self.doctype, permtype, doc=self):
			raise self._site.PermissionError(f"{self.doctype}:{permtype}")

	def has_permlevel_access_to(self, fieldname: str, permission_type: str = "read") -> bool:
		if self.doctype == "Leave Application" and fieldname == "status" and permission_type == "write":
			return bool(set(self._site.roles) & {"Leave Approver", "HR User", "HR Manager"})
		return True

	def insert(self):
		self.check_permission("create")
		self._fields.setdefault("owner", self._site.user)
		self._fields.setdefault("docstatus", 0)
		if self.doctype == "Leave Application":
			self._fields.setdefault("status", "Open")
			self._validate_leave_application()
		seq = self._site.next_seq()
		prefix = "HR-LAL" if self.doctype == "Leave Allocation" else "HR-LAP"
		self._fields["name"] = f"{prefix}-{seq:04d}"
		self._fields["modified"] = "1"
		self._site.records.setdefault(self.doctype, {})[self._fields["name"]] = copy.deepcopy(self._fields)
		return self

	def submit(self):
		self.check_permission("submit")
		if self.doctype == "Leave Allocation":
			self._fields["total_leaves_allocated"] = float(self._fields["new_leaves_allocated"])
			self._site.ledger.append({
				"transaction_type": "Leave Allocation",
				"transaction_name": self._fields["name"],
				"employee": self._fields["employee"],
				"leave_type": self._fields["leave_type"],
				"from_date": self._fields["from_date"],
				"to_date": self._fields["to_date"],
				"leaves": float(self._fields["total_leaves_allocated"]),
				"docstatus": 1,
			})
		elif self.doctype == "Leave Application":
			if self._fields.get("status") in {"Open", "Cancelled"}:
				raise self._site.ValidationError("Only Leave Applications with status 'Approved' and 'Rejected' can be submitted")
			self._validate_leave_application()
			if self._fields.get("status") == "Approved":
				self._site.ledger.append({
					"transaction_type": "Leave Application",
					"transaction_name": self._fields["name"],
					"employee": self._fields["employee"],
					"leave_type": self._fields["leave_type"],
					"from_date": self._fields["from_date"],
					"to_date": self._fields["to_date"],
					"leaves": -float(self._fields["total_leave_days"]),
					"docstatus": 1,
				})
		self._fields["docstatus"] = 1
		self._fields["modified"] = str(int(self.modified) + 1)
		self._site.records[self.doctype][self._fields["name"]] = copy.deepcopy(self._fields)
		return self

	def cancel(self):
		self.check_permission("cancel")
		if self.doctype == "Leave Application":
			self._fields["status"] = "Cancelled"
			for row in self._site.ledger:
				if row["transaction_type"] == "Leave Application" and row["transaction_name"] == self._fields["name"]:
					row["docstatus"] = 2
		self._fields["docstatus"] = 2
		self._fields["modified"] = str(int(self.modified) + 1)
		self._site.records[self.doctype][self._fields["name"]] = copy.deepcopy(self._fields)
		return self

	def _validate_leave_application(self) -> None:
		days = _days_inclusive(self._fields["from_date"], self._fields["to_date"])
		self._fields["total_leave_days"] = days
		if self._fields.get("status") != "Rejected":
			consumption = self._site.get_leave_balance_on(
				self._fields["employee"], self._fields["leave_type"],
				self._fields["from_date"], to_date=self._fields["to_date"],
				consider_all_leaves_in_the_allocation_period=True, for_consumption=True,
				leave_application=self._fields.get("name"),
			)["leave_balance_for_consumption"]
			if consumption < days or not consumption:
				raise self._site.InsufficientLeaveBalanceError(
					f"Insufficient leave balance for Leave Type {self._fields['leave_type']}"
				)


class _HrmsTenantSite:
	"""One isolated Frappe + HRMS 16.62.0 tenant site (`hr04`)."""

	class DoesNotExistError(LookupError):
		pass

	class ValidationError(ValueError):
		pass

	class InsufficientLeaveBalanceError(ValidationError):
		pass

	class AppNotInstalledError(ImportError):
		pass

	def __init__(
		self,
		site_name: str,
		*,
		versions: dict[str, str] | None = None,
		licenses: dict[str, str] | None = None,
		doctypes: tuple[str, ...] = ("Shift Assignment", "Leave Allocation", "Leave Application"),
		site_environment: str = "trial",
		in_test: bool = True,
		extra_config: dict | None = None,
	) -> None:
		self.PermissionError = PermissionError
		self.site_name = site_name
		self.apps = ["frappe", "erpnext", "hrms", "platform_core", "hrms_bridge"]
		self.versions = {"hrms": "16.62.0", "erpnext": "16.6.0"} if versions is None else dict(versions)
		self.licenses = {"hrms": GPL, "erpnext": GPL} if licenses is None else dict(licenses)
		self.doctypes = set(doctypes)
		self.conf = {"sdk_enabled_apps": ["hrms_bridge"], "site_environment": site_environment, **(extra_config or {})}
		self.flags = SimpleNamespace(in_test=in_test)
		self.user = APPROVER_USER
		self.roles: tuple[str, ...] = ("Employee", "Leave Approver", "HR User")
		self.principal = "human_session"
		self.ai_enabled = True
		self.model_prompts: list[list[dict]] = []
		self.employees = {EMP_ONE: EMP_ONE_USER, EMP_TWO: EMP_TWO_USER}
		self.records: dict[str, dict[str, dict]] = {}
		self.ledger: list[dict] = []
		self._seq = 0
		self._cache: dict[str, object] = {}

	def next_seq(self) -> int:
		self._seq += 1
		return self._seq

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, **_options) -> bool:
		roles = set(self.roles)
		if doctype == "Leave Allocation":
			if ptype == "read":
				return bool(roles & {"Employee", "Leave Approver", "HR User", "HR Manager"})
			return bool(roles & {"HR User", "HR Manager"}) and ptype in {"create", "write", "submit", "cancel"}
		if doctype == "Leave Application":
			if ptype == "read":
				return bool(roles & {"Employee", "Leave Approver", "HR User", "HR Manager"})
			if ptype in {"create", "write"}:
				return bool(roles & {"Employee", "Leave Approver", "HR User", "HR Manager"})
			if ptype in {"submit", "cancel"}:
				return bool(roles & {"Leave Approver", "HR User", "HR Manager"})
		if doctype == "Shift Assignment":
			return bool(roles & {"Employee", "Leave Approver", "HR User", "HR Manager"})
		return False

	def get_doc(self, first, name: str | None = None):
		if isinstance(first, dict):
			return _HrmsStandInDoc(self, first)
		stored = self.records.get(first, {}).get(name or "")
		if stored is None:
			raise self.DoesNotExistError(f"{first} {name}")
		return _HrmsStandInDoc(self, stored)

	def get_leave_balance_on(
		self,
		employee: str,
		leave_type: str,
		date: str,
		to_date: str | None = None,
		consider_all_leaves_in_the_allocation_period: bool = False,
		for_consumption: bool = False,
		leave_application: str | None = None,
	):
		allocated = sum(
			row["leaves"] for row in self.ledger
			if row["docstatus"] == 1 and row["transaction_type"] == "Leave Allocation"
			and row["employee"] == employee and row["leave_type"] == leave_type
			and row["from_date"] <= date <= row["to_date"]
		)
		taken_negative = sum(
			row["leaves"] for row in self.ledger
			if row["docstatus"] == 1 and row["transaction_type"] == "Leave Application"
			and row["employee"] == employee and row["leave_type"] == leave_type
		)
		remaining = float(allocated + taken_negative)
		if for_consumption:
			return {"leave_balance": remaining, "leave_balance_for_consumption": remaining}
		return remaining

	def get_leave_details(self, employee: str, date: str) -> dict:
		leave_allocation: dict[str, dict] = {}
		types = {
			row["leave_type"] for row in self.ledger
			if row["docstatus"] == 1 and row["transaction_type"] == "Leave Allocation"
			and row["employee"] == employee and row["from_date"] <= date <= row["to_date"]
		}
		for leave_type in sorted(types):
			allocated = sum(
				row["leaves"] for row in self.ledger
				if row["docstatus"] == 1 and row["transaction_type"] == "Leave Allocation"
				and row["employee"] == employee and row["leave_type"] == leave_type
				and row["from_date"] <= date <= row["to_date"]
			)
			taken = sum(
				-row["leaves"] for row in self.ledger
				if row["docstatus"] == 1 and row["transaction_type"] == "Leave Application"
				and row["employee"] == employee and row["leave_type"] == leave_type
			)
			pending = sum(
				float(app["total_leave_days"]) for app in self.records.get("Leave Application", {}).values()
				if app["employee"] == employee and app["leave_type"] == leave_type
				and app["status"] == "Open" and int(app.get("docstatus") or 0) == 0
			)
			remaining = float(allocated - taken)
			leave_allocation[leave_type] = {
				"total_leaves": float(allocated),
				"expired_leaves": 0.0,
				"leaves_taken": float(taken),
				"leaves_pending_approval": float(pending),
				"remaining_leaves": remaining,
			}
		return {"leave_allocation": leave_allocation, "leave_approver": APPROVER_USER, "lwps": []}

	def build_frappe_module(self) -> types.ModuleType:
		site = self

		def get_hooks(hook: str, app_name: str | None = None):
			if app_name == "hrms_bridge":
				declared = getattr(importlib.import_module("hrms_bridge.hooks"), hook, None)
				return [] if declared is None else (declared if isinstance(declared, list) else [declared])
			if hook == "app_license" and app_name in site.licenses:
				return [site.licenses[app_name]]
			return []

		def get_attr(path: str):
			if path == "hrms.hr.doctype.leave_application.leave_application.get_leave_details":
				return site.get_leave_details
			if path == "hrms.hr.doctype.leave_application.leave_application.get_leave_balance_on":
				return site.get_leave_balance_on
			app, _dot, attribute = path.partition(".")
			if app not in site.apps:
				raise site.AppNotInstalledError(app)
			if attribute == "__version__":
				if app not in site.versions:
					raise site.AppNotInstalledError(app)
				return site.versions[app]
			module_path, _dot, attr_name = path.rpartition(".")
			return getattr(importlib.import_module(module_path), attr_name)

		def db_get_value(doctype: str, name_or_filters, fieldname: str):
			if doctype == "Employee" and fieldname == "user_id":
				return site.employees.get(str(name_or_filters))
			if doctype == "Leave Type" and fieldname == "is_lwp":
				return 0
			return None

		def throw_error(message: str, exc=None):
			raise (exc or site.ValidationError)(message)

		stand_in = SimpleNamespace(
			conf=site.conf,
			flags=site.flags,
			local=SimpleNamespace(site=site.site_name, conf=site.conf),
			session=SimpleNamespace(user=site.user),
			cache=SimpleNamespace(
				get_value=lambda key, **_kw: site._cache.get(key),
				set_value=lambda key, val, **_kw: site._cache.__setitem__(key, val),
				delete_value=lambda key, **_kw: site._cache.pop(key, None),
			),
			get_installed_apps=lambda **_kw: list(site.apps),
			get_roles=lambda _user=None: list(site.roles),
			has_permission=site.has_permission,
			get_doc=site.get_doc,
			get_hooks=get_hooks,
			get_attr=get_attr,
			db=SimpleNamespace(
				exists=lambda doctype_kind, target_name: (
					target_name in site.doctypes if doctype_kind == "DocType"
					else target_name in site.records.get(doctype_kind, {})
				),
				get_value=db_get_value,
			),
			throw=throw_error,
			whitelist=lambda **_kw: (lambda fn: fn),
			PermissionError=site.PermissionError,
			ValidationError=site.ValidationError,
			DoesNotExistError=site.DoesNotExistError,
			AppNotInstalledError=site.AppNotInstalledError,
		)
		vars(stand_in)["_"] = lambda text, context=None: text
		return _FrappeProxy(stand_in)

	@contextmanager
	def activate(self, actor_key: str = "approver"):
		previous_user, previous_roles = self.user, self.roles
		self.user, self.roles = _actor_profile(actor_key)
		frappe_mod = self.build_frappe_module()
		rate_limiter = types.ModuleType("frappe.rate_limiter")
		rate_limiter.rate_limit = lambda **_kw: (lambda fn: fn)

		def require_human(_stage: str, tool: str | None = None) -> None:
			if self.principal != "human_session":
				raise PermissionError(f"Human session required for {tool or 'write'}.")

		def complete(_route: str, messages: list[dict], schema=None, limit=None) -> dict:
			if not self.ai_enabled:
				raise TimeoutError("Model gateway timed out.")
			self.model_prompts.append(messages)
			payload = json.loads(messages[-1]["content"])
			recommended = "approve" if payload["sufficient_balance"] else "reject"
			return {"text": json.dumps({"decision": recommended, "summary": "Balance verified."})}

		access_mod = SimpleNamespace(require_human=require_human)
		gateway_mod = SimpleNamespace(complete=complete)
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {
				"frappe": frappe_mod,
				"frappe.rate_limiter": rate_limiter,
				"platform_core.ai.access": access_mod,
				"platform_core.model_gateway.api": gateway_mod,
			}))
			stack.enter_context(patch.object(platform_core.ai, "access", access_mod, create=True))
			stack.enter_context(patch.object(platform_core.model_gateway, "api", gateway_mod, create=True))
			loaded_sub = sys.modules.get("platform_core.subscription")
			if loaded_sub is not None:
				stack.enter_context(patch.object(loaded_sub, "frappe", frappe_mod))
			try:
				yield frappe_mod
			finally:
				self.user, self.roles = previous_user, previous_roles


class _ScopedLeavePort:
	"""Runs each LeaveApprovalPort call inside the activated tenant and role context."""

	def __init__(self, inner: LeaveApprovalPort, site: _HrmsTenantSite, actor_key: str) -> None:
		self._inner, self._site, self._actor_key = inner, site, actor_key

	def read_balance(self, tenant_id: str, employee: str, leave_type: str, as_of: str) -> LeaveBalance:
		with self._site.activate(self._actor_key):
			return self._inner.read_balance(tenant_id, employee, leave_type, as_of)

	def allocate(self, tenant_id: str, employee: str, leave_type: str, from_date: str, to_date: str, days: float) -> str:
		with self._site.activate(self._actor_key):
			return self._inner.allocate(tenant_id, employee, leave_type, from_date, to_date, days)

	def open_application(self, tenant_id: str, employee: str, leave_type: str, from_date: str, to_date: str, *, reason: str = "", leave_approver: str | None = None):
		with self._site.activate(self._actor_key):
			return self._inner.open_application(tenant_id, employee, leave_type, from_date, to_date, reason=reason, leave_approver=leave_approver)

	def get_application(self, tenant_id: str, name: str):
		with self._site.activate(self._actor_key):
			return self._inner.get_application(tenant_id, name)

	def approve(self, tenant_id: str, name: str, *, expected_version: str):
		with self._site.activate(self._actor_key):
			return self._inner.approve(tenant_id, name, expected_version=expected_version)

	def cancel(self, tenant_id: str, name: str, *, expected_version: str):
		with self._site.activate(self._actor_key):
			return self._inner.cancel(tenant_id, name, expected_version=expected_version)


class HrmsTrialProfileLeaveContractTest(LeaveApprovalContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.sites = {
			TENANT_A: _HrmsTenantSite(TENANT_A),
			TENANT_B: _HrmsTenantSite(TENANT_B),
		}

	def service_as(self, tenant_id: str, actor_key: str) -> LeaveApprovalService:
		site = self.sites[tenant_id]
		return LeaveApprovalService(_ScopedLeavePort(HrmsLeaveApprovalAdapter(), site, actor_key))


class Hr04ProfileAiAndBoundaryTest(unittest.TestCase):
	def test_cc_p671_trial_profile_verifies_version_range_license_capabilities_and_refuses_production(self) -> None:
		site = _HrmsTenantSite(TENANT_A)
		with site.activate("approver") as runtime:
			checked = ensure_hr04_trial_profile(runtime)
			self.assertEqual((checked["trial"], checked["compatible"]), ("hr04", True))
			capabilities = Registry.current().check_permission("hrms_bridge.hr_profile", "hr_capabilities")()
		self.assertEqual(
			[cap["id"] for cap in capabilities["capabilities"]],
			["shift_assignment", "leave_allocation", "leave_application"],
		)
		with site.activate("viewer"):
			unpermitted = Registry.current().check_permission("hrms_bridge.hr_profile", "hr_capabilities")()
		self.assertEqual(unpermitted["capabilities"], [])

		for bad_site in (
			_HrmsTenantSite(TENANT_A, versions={"hrms": "15.40.0", "erpnext": "16.6.0"}),
			_HrmsTenantSite(TENANT_A, licenses={"hrms": "Proprietary", "erpnext": GPL}),
			_HrmsTenantSite(TENANT_A, doctypes=("Shift Assignment",)),
			_HrmsTenantSite(TENANT_A, extra_config={"closed_app_modules": ["hrms"]}),
		):
			with bad_site.activate("approver") as runtime, self.assertRaises(IncompatibleProfileError):
				verify_hr04_trial_profile(runtime, ensure_compatible=True)

		for live_env in ("production", ""):
			live_site = _HrmsTenantSite(TENANT_A, site_environment=live_env, in_test=False)
			with live_site.activate("approver") as runtime, self.assertRaises(ProductionTrialRefusedError):
				ensure_hr04_trial_profile(runtime)

	def test_cc_p671_ai_contract_masks_personal_data_writes_nothing_and_degrades_gracefully(self) -> None:
		site = _HrmsTenantSite(TENANT_A)
		with site.activate("approver"):
			site_leave_service().allocate_leave(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-01-01", "2027-12-31", 5.0)
		with site.activate("employee_one"):
			draft = site_leave_service().open_application(
				TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-07-01", "2027-07-02",
				reason="Private clinic surgery for Ayse Yilmaz", leave_approver=APPROVER_USER,
			)
		with site.activate("approver"):
			suggestion = suggest_leave_decision(TENANT_A, draft.name)
			self.assertEqual((suggestion["decision"], suggestion["needs_human_approval"], suggestion["sufficient_balance"]), ("approve", True, True))
			self.assertEqual(site_leave_service().get_application(TENANT_A, draft.name).status, "Open")

		serialized_prompt = json.dumps(site.model_prompts)
		for secret in (EMP_ONE, EMP_ONE_USER, APPROVER_USER, "Ayse", "Private clinic surgery"):
			self.assertNotIn(secret, serialized_prompt)

		site.principal = "agent_token"
		with site.activate("approver"), self.assertRaises(UnauthorizedLeaveApprovalError):
			site_leave_service().approve_application(TENANT_A, draft.name, expected_version=draft.version)
		site.principal = "human_session"
		with site.activate("approver"):
			self.assertEqual(site_leave_service().get_application(TENANT_A, draft.name).status, "Open")

		site.ai_enabled = False
		with site.activate("approver"):
			with self.assertRaises(TimeoutError):
				suggest_leave_decision(TENANT_A, draft.name)
			approved = site_leave_service().approve_application(TENANT_A, draft.name, expected_version=draft.version)
			self.assertEqual(approved.status, "Approved")
			self.assertEqual(site_leave_service().read_balance(TENANT_A, EMP_ONE, LEAVE_TYPE, "2027-07-01").remaining, 3.0)

	def test_cc_p671_domain_port_excludes_frappe_hrms_and_document_classes(self) -> None:
		tree = ast.parse(Path(leave_port.__file__).read_text(encoding="utf-8"))
		imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
		imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
		self.assertLessEqual(imported - {""}, {"__future__", "collections", "dataclasses", "datetime", "typing"})
		identifiers = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(identifiers & {"frappe", "hrms", "Document", "sql", "model_gateway"})


if __name__ == "__main__":
	unittest.main()
