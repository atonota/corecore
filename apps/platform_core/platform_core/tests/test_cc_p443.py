# SPDX-License-Identifier: MIT
"""CC-P443: verify team occupancy from ERPNext tasks, timesheets and country work calendars."""

from __future__ import annotations

import ast
import copy
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
CORE_APP, BRIDGE_APP = REPO / "apps" / "platform_core", REPO / "apps" / "erpnext_bridge"
for app_path in (CORE_APP, BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

SITE_NAME, COUNTRY_TR, PROJECT_ALPHA = "cc-p443.example.test", "Turkiye", "PROJ-0001"
COMPANY_ALPHA, COMPANY_BETA = "Demo Sirket A", "Demo Sirket B"
EMP_HOLIDAY, EMP_LEAVE, EMP_BETA = "HR-EMP-0001", "HR-EMP-0002", "HR-EMP-0099"
USER_MANAGER, USER_BETA_MANAGER = "manager@cc-p443.example.test", "beta.manager@cc-p443.example.test"
USER_HOLIDAY, USER_LEAVE = "holiday.member@cc-p443.example.test", "leave.member@cc-p443.example.test"
FORBIDDEN_SCORING_KEYS = {"score", "rating", "rank", "grade", "performance", "efficiency"}


class FakePermissionError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeDoesNotExistError(Exception):
	http_status_code = 404


class TrialRecord:
	"""In-memory Frappe document supporting attribute and `.get()` access without dict indexing."""

	def __init__(self, fields: dict):
		self._fields = {
			key: [TrialRecord(row) for row in stored] if isinstance(stored, list) and all(isinstance(row, dict) for row in stored) else stored
			for key, stored in fields.items()
		}

	def get(self, key: str, default: object = None) -> object:
		return self._fields.get(key, default)

	def __getattr__(self, key: str):
		if key.startswith("_") or key not in self._fields:
			raise AttributeError(key)
		return self._fields[key]


def _match(row: dict, filters: dict) -> bool:
	for field, cond in filters.items():
		stored = row.get(field)
		if isinstance(cond, list | tuple) and len(cond) == 2:
			op, target = cond
			if (op == "in" and stored not in target) or (op == "not in" and stored in target):
				return False
			if (op == "<=" and (stored is None or str(stored) > str(target))) or (op == ">=" and (stored is None or str(stored) < str(target))):
				return False
			if op == "between" and (stored is None or not (str(target[0]) <= str(stored) <= str(target[1]))):
				return False
		elif stored != cond:
			return False
	return True


class TrialFrappe(types.ModuleType):
	"""In-memory `frappe` module for one request on the `cc-p443` trial site."""

	PermissionError, ValidationError, DoesNotExistError = FakePermissionError, FakeValidationError, FakeDoesNotExistError

	def __init__(self, site: OccupancyTrialSite):
		super().__init__("frappe")
		self._site = site
		self.session = types.SimpleNamespace(user=site.user)
		self.local = types.SimpleNamespace(site=site.name, response_headers=site.response_headers)
		self.conf = site.conf
		self.db = types.SimpleNamespace(get_value=site.db_get_value, exists=site.db_exists, get_single_value=lambda *_a, **_kw: None)
		self.get_doc, self.get_list, self.has_permission = site.get_doc, site.get_list, site.has_permission
		vars(self)["_"] = lambda text, context=None: text

	def get_roles(self, user=None):
		return list(self._site.roles.get(user or self._site.user, ()))

	def get_installed_apps(self, **_kw):
		return list(self._site.installed_apps)

	def get_hooks(self, hook_name: str, app_name: str | None = None):
		return self._site.bridge_hooks().get(hook_name, [])

	@staticmethod
	def throw(msg, exc=FakeValidationError):
		raise exc(msg)

	@staticmethod
	def whitelist(methods=None, allow_guest=False):
		def register(fn):
			fn.whitelisted = True
			fn.allowed_methods = list(methods) if methods else ["GET", "POST"]
			return fn

		return register


class OccupancyTrialSite:
	"""Isolated `cc-p443` trial site with two companies, work calendar, tasks, timesheets and optional HR."""

	def __init__(self, *, with_hrms: bool = True, conf: dict | None = None):
		self.name = SITE_NAME
		self.installed_apps = ["frappe", "erpnext", "platform_core", "erpnext_bridge", *(["hrms"] if with_hrms else [])]
		self.conf, self.user, self.response_headers = dict(conf or {}), USER_MANAGER, {}
		self.roles = {
			USER_MANAGER: ["Projects Manager", "HR Manager", "Employee"],
			USER_HOLIDAY: ["Projects User", "Employee"],
			USER_LEAVE: ["Projects User", "Employee"],
			USER_BETA_MANAGER: ["Projects Manager", "HR Manager"],
			"Guest": ["Guest"],
		}
		self.user_companies = {
			USER_MANAGER: {COMPANY_ALPHA}, USER_HOLIDAY: {COMPANY_ALPHA},
			USER_LEAVE: {COMPANY_ALPHA}, USER_BETA_MANAGER: {COMPANY_BETA},
		}
		self.doctypes = {"Company", "Employee", "Project", "Task", "Timesheet", "ToDo", "PLT Work Calendar"}
		if with_hrms:
			self.doctypes |= {"Leave Application", "Shift Assignment", "Shift Type", "HR Settings"}
		self.tables: dict[str, dict[str, dict]] = {
			"Company": {
				COMPANY_ALPHA: {"doctype": "Company", "name": COMPANY_ALPHA, "country": COUNTRY_TR},
				COMPANY_BETA: {"doctype": "Company", "name": COMPANY_BETA, "country": COUNTRY_TR},
			},
			"PLT Work Calendar": {
				"TR-2027": {
					"doctype": "PLT Work Calendar", "name": "TR-2027", "country": COUNTRY_TR, "year": 2027,
					"monday": 1, "tuesday": 1, "wednesday": 1, "thursday": 1, "friday": 1, "saturday": 0, "sunday": 0,
					"exceptions": [{"exception_date": "2027-10-29", "exception_type": "Holiday", "description": "Republic Day"}],
				}
			},
			"Employee": {
				EMP_HOLIDAY: {"doctype": "Employee", "name": EMP_HOLIDAY, "company": COMPANY_ALPHA, "user_id": USER_HOLIDAY, "status": "Active"},
				EMP_LEAVE: {"doctype": "Employee", "name": EMP_LEAVE, "company": COMPANY_ALPHA, "user_id": USER_LEAVE, "status": "Active"},
				EMP_BETA: {"doctype": "Employee", "name": EMP_BETA, "company": COMPANY_BETA, "user_id": USER_BETA_MANAGER, "status": "Active"},
			},
			"Project": {PROJECT_ALPHA: {"doctype": "Project", "name": PROJECT_ALPHA, "company": COMPANY_ALPHA, "status": "Open"}},
			"Task": {
				"TASK-0001": {
					"doctype": "Task", "name": "TASK-0001", "subject": "Prepare release plan", "company": COMPANY_ALPHA,
					"project": PROJECT_ALPHA, "status": "Working", "is_group": 0, "exp_start_date": "2027-10-25",
					"exp_end_date": "2027-10-29", "expected_time": 24.0, "depends_on": [],
				},
				"TASK-0002": {
					"doctype": "Task", "name": "TASK-0002", "subject": "Verify integration step", "company": COMPANY_ALPHA,
					"project": PROJECT_ALPHA, "status": "Open", "is_group": 0, "exp_start_date": "2027-10-25",
					"exp_end_date": "2027-10-28", "expected_time": 12.0, "depends_on": [{"task": "TASK-0001"}],
				},
			},
			"ToDo": {
				"TODO-1": {"doctype": "ToDo", "name": "TODO-1", "reference_type": "Task", "reference_name": "TASK-0001", "allocated_to": USER_HOLIDAY, "status": "Open"},
				"TODO-2": {"doctype": "ToDo", "name": "TODO-2", "reference_type": "Task", "reference_name": "TASK-0002", "allocated_to": USER_LEAVE, "status": "Open"},
			},
			"Timesheet": {
				"TS-0001": {
					"doctype": "Timesheet", "name": "TS-0001", "company": COMPANY_ALPHA, "employee": EMP_HOLIDAY,
					"docstatus": 1, "start_date": "2027-10-25", "end_date": "2027-10-26",
					"time_logs": [{"task": "TASK-0001", "project": PROJECT_ALPHA, "from_time": "2027-10-25 09:00:00", "hours": 8.0}],
				}
			},
			"Leave Application": {
				"HR-LAP-0001": {
					"doctype": "Leave Application", "name": "HR-LAP-0001", "company": COMPANY_ALPHA, "employee": EMP_LEAVE,
					"docstatus": 1, "status": "Approved", "from_date": "2027-10-28", "to_date": "2027-10-29", "half_day": 0,
				}
			},
			"Shift Type": {"Day Shift": {"doctype": "Shift Type", "name": "Day Shift", "start_time": "09:00:00", "end_time": "17:00:00"}},
			"Shift Assignment": {
				"HR-SHA-0001": {
					"doctype": "Shift Assignment", "name": "HR-SHA-0001", "company": COMPANY_ALPHA, "employee": EMP_LEAVE,
					"shift_type": "Day Shift", "docstatus": 1, "status": "Active", "start_date": "2027-10-01", "end_date": "2027-10-31",
				}
			},
		}

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, throw: bool = False, **_kw) -> bool:
		if self.user == "Guest" or ptype != "read" or doctype not in self.doctypes:
			allowed = False
		elif doctype in {"Leave Application", "Shift Assignment", "Shift Type"}:
			allowed = bool(set(self.roles.get(self.user, ())) & {"HR Manager", "Projects Manager", "Employee"})
		else:
			allowed = bool(self.user_companies.get(self.user))
		if allowed and doc is not None:
			record = self.get_doc(doctype, doc) if isinstance(doc, str) else doc
			rec_company = record.get("name") if doctype == "Company" else (record.get("company") if hasattr(record, "get") else None)
			if rec_company and rec_company not in self.user_companies.get(self.user, set()):
				allowed = False
		if not allowed and throw:
			raise FakePermissionError(f"Denied {doctype}")
		return allowed

	def get_doc(self, doctype: str, name: str) -> TrialRecord:
		row = self.tables.get(doctype, {}).get(name)
		if row is None:
			raise FakeDoesNotExistError(f"{doctype} {name}")
		return TrialRecord(row)

	def get_list(self, doctype: str, filters=None, fields=None, limit_page_length: int = 20, **_kw) -> list[dict]:
		rows = []
		for row in self.tables.get(doctype, {}).values():
			if (not filters or _match(row, filters)) and self.has_permission(doctype, "read", doc=TrialRecord(row)):
				rows.append({f: row.get(f) for f in fields} if fields else dict(row))
		return rows[:limit_page_length]

	def db_get_value(self, doctype: str, filters, fieldname="name", as_dict: bool = False):
		table = self.tables.get(doctype, {})
		row = table.get(filters) if isinstance(filters, str) else next((c for c in table.values() if _match(c, filters)), None)
		if row is None:
			return None
		return row.get(fieldname) if isinstance(fieldname, str) else ({f: row.get(f) for f in fieldname} if as_dict else [row.get(f) for f in fieldname])

	def db_exists(self, doctype: str, name: str) -> bool:
		return (name in self.doctypes) if doctype == "DocType" else (name in self.tables.get(doctype, {}))

	def bridge_hooks(self) -> dict[str, object]:
		tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
		return {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}

	def runtime_modules(self) -> dict[str, types.ModuleType]:
		pwd_mod = types.ModuleType("frappe.utils.password")
		pwd_mod.get_encryption_key = lambda: "trial-site-key-cc-p443"
		frappe_utils = types.ModuleType("frappe.utils")
		frappe_utils.password = pwd_mod
		return {"frappe": TrialFrappe(self), "frappe.utils": frappe_utils, "frappe.utils.password": pwd_mod}


class OccupancyTrialCase(unittest.TestCase):
	"""Base harness calling `verify_team_occupancy` through `erpnext_bridge/hooks.py`."""

	def call_occupancy(self, site: OccupancyTrialSite, **params) -> dict:
		with patch.dict(sys.modules, site.runtime_modules()):
			hooks = site.bridge_hooks()
			target = hooks["app_module_actions"]["verify_team_occupancy"]
			self.assertIn(target, hooks["website_user_allowed_methods"])
			mod_name, _dot, fn_name = target.rpartition(".")
			for loaded in [k for k in sys.modules if k.startswith("erpnext_bridge.")]:
				sys.modules.pop(loaded, None)
			endpoint = getattr(importlib.import_module(mod_name), fn_name)
			self.assertTrue(getattr(endpoint, "whitelisted", False))
			return endpoint(**params)


class TestTeamOccupancyVerification(OccupancyTrialCase):
	def test_cc_p443_a_holiday_and_leave_reduce_working_hours(self):
		site = OccupancyTrialSite(with_hrms=True)
		before = copy.deepcopy(site.tables)
		report = self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31")

		self.assertEqual((report["status"], report["incomplete"], report["hr_leave_applied"], report["hr_shift_applied"]), ("complete", False, True, True))
		by_emp = {row["employee"]: row for row in report["members"]}
		holiday_member, leave_member = by_emp[EMP_HOLIDAY], by_emp[EMP_LEAVE]
		self.assertEqual((holiday_member["holiday_hours"], holiday_member["leave_hours"], holiday_member["available_hours"]), ("8.00", "0.00", "32.00"))
		self.assertEqual((holiday_member["assigned_hours"], holiday_member["logged_hours"], holiday_member["occupancy_ratio"]), ("24.00", "8.00", "0.7500"))
		self.assertEqual((leave_member["holiday_hours"], leave_member["leave_hours"], leave_member["available_hours"]), ("8.00", "8.00", "24.00"))
		self.assertEqual((leave_member["assigned_hours"], leave_member["occupancy_ratio"]), ("12.00", "0.5000"))
		self.assertEqual(leave_member["estimated_tasks"][0]["blocked_by"], ["TASK-0001"])
		self.assertEqual(site.tables, before)

		no_hr = self.call_occupancy(OccupancyTrialSite(with_hrms=False), company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31")
		self.assertEqual((no_hr["hr_leave_applied"], no_hr["hr_shift_applied"]), (False, False))
		self.assertEqual({row["employee"]: row for row in no_hr["members"]}[EMP_LEAVE]["available_hours"], "32.00")

	def test_cc_p443_b_unestimated_task_is_reported_as_incomplete_not_zero(self):
		site = OccupancyTrialSite(with_hrms=True)
		site.tables["Task"]["TASK-0003"] = {
			"doctype": "Task", "name": "TASK-0003", "subject": "Investigate customer report", "company": COMPANY_ALPHA,
			"project": PROJECT_ALPHA, "status": "Open", "is_group": 0, "exp_start_date": "2027-10-26",
			"exp_end_date": "2027-10-28", "expected_time": 0.0, "depends_on": [],
		}
		site.tables["ToDo"]["TODO-3"] = {
			"doctype": "ToDo", "name": "TODO-3", "reference_type": "Task", "reference_name": "TASK-0003", "allocated_to": USER_HOLIDAY, "status": "Open"
		}

		report = self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31")
		self.assertEqual((report["status"], report["incomplete"], report["missing_information"]), ("incomplete", True, ["missing_task_duration"]))
		member = {row["employee"]: row for row in report["members"]}[EMP_HOLIDAY]
		self.assertEqual((member["status"], member["incomplete"], member["missing_information"]), ("incomplete", True, ["missing_task_duration"]))
		self.assertIsNone(member["assigned_hours"])
		self.assertIsNone(member["occupancy_ratio"])
		self.assertEqual(member["known_assigned_hours"], "24.00")
		self.assertEqual((member["unestimated_tasks"][0]["task"], member["unestimated_tasks"][0]["expected_hours"]), ("TASK-0003", None))

	def test_cc_p443_c_non_manager_cannot_read_other_persons_occupancy(self):
		site = OccupancyTrialSite(with_hrms=True)
		site.user = USER_HOLIDAY
		with self.assertRaises(FakePermissionError):
			self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31", employee=EMP_LEAVE)
		with self.assertRaises(FakePermissionError):
			self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31")
		own = self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31", employee=EMP_HOLIDAY)
		self.assertEqual([row["employee"] for row in own["members"]], [EMP_HOLIDAY])

	def test_employee_monitoring_no_scoring_and_ai_masking(self):
		monitoring_conf = {"employee_monitoring": {"locations": {USER_HOLIDAY: "DE", USER_LEAVE: "FR"}, "rules": {"DE": "anonymized", "FR": "off"}}}
		site = OccupancyTrialSite(with_hrms=True, conf=monitoring_conf)
		site.tables["Task"]["TASK-0001"]["subject"] = "Contact client@example.test about plan"

		report = self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31")
		self.assertEqual(len(report["members"]), 1)
		row = report["members"][0]
		self.assertTrue(row["employee"].startswith("user-") and row["user"] == row["employee"])
		self.assertNotIn(USER_HOLIDAY, str(report))
		self.assertNotIn(USER_LEAVE, str(report))
		self.assertIn("[REDACTED]", row["estimated_tasks"][0]["subject"])
		for forbidden in FORBIDDEN_SCORING_KEYS:
			self.assertNotIn(forbidden, report)
			self.assertNotIn(forbidden, row)

		for target_emp in (EMP_HOLIDAY, EMP_LEAVE):
			with self.assertRaises(FakePermissionError):
				self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31", employee=target_emp)

		fake_pydantic = types.ModuleType("pydantic")
		fake_pydantic.BaseModel = object
		fake_pydantic.ConfigDict = lambda **kw: dict(kw)
		fake_pydantic.Field = lambda **kw: dict(kw)
		with patch.dict(sys.modules, {**OccupancyTrialSite(with_hrms=True).runtime_modules(), "pydantic": fake_pydantic}):
			ai_mod = importlib.reload(importlib.import_module("erpnext_bridge.occupancy_ai_tools"))
			ai_reply = ai_mod.read_team_occupancy(company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31")
			self.assertNotIn(USER_HOLIDAY, str(ai_reply))
			self.assertEqual(ai_reply["members"][0]["user"], "[REDACTED]")

		denied_site = OccupancyTrialSite(with_hrms=True)
		denied_site.user = USER_HOLIDAY
		with patch.dict(sys.modules, {**denied_site.runtime_modules(), "pydantic": fake_pydantic}):
			ai_mod = importlib.reload(importlib.import_module("erpnext_bridge.occupancy_ai_tools"))
			with self.assertRaises(FakePermissionError):
				ai_mod.read_team_occupancy(company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31", employee=EMP_LEAVE)

		for path in (CORE_APP / "platform_core" / "sdk").rglob("*.py"):
			for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
				if isinstance(node, ast.Import):
					self.assertFalse({alias.name.split(".")[0] for alias in node.names} & {"erpnext", "erpnext_bridge", "hrms"})
				elif isinstance(node, ast.ImportFrom) and node.module:
					self.assertNotIn(node.module.split(".")[0], {"erpnext", "erpnext_bridge", "hrms"})


if __name__ == "__main__":
	unittest.main()
