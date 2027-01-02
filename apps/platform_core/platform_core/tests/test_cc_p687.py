# SPDX-License-Identifier: MIT
"""CC-P687: verify production capacity through the ERPNext Workstation calendar."""

from __future__ import annotations

import copy
import importlib
import sys
import types
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p443 import FakeDoesNotExistError, FakePermissionError, FakeValidationError, OccupancyTrialSite, TrialRecord

COMPANY_A, COMPANY_B, WORKSTATION, PLAN = "Demo Fabrika A", "Demo Fabrika B", "WS-CNC-01", "MFG-PP-0001"
USER_PLANNER, USER_OTHER_TENANT = "planner@cc-p687.example.test", "planner@other-tenant.example.test"
WEEKEND = ["2027-10-30", "2027-10-31"]


def _order(name: str, plan: str | None, start: str, end: str, minutes: float) -> dict:
	return {
		"doctype": "Work Order", "name": name, "company": COMPANY_A, "production_plan": plan, "status": "Not Started", "docstatus": 1,
		"operations": [{"operation": "Milling", "workstation": WORKSTATION, "status": "Pending", "planned_start_time": start, "planned_end_time": end, "time_in_mins": minutes}],
	}


def _throw(msg, exc=FakeValidationError):
	raise exc(msg)


class CapacityTrialSite:
	"""Isolated erp04 trial site: two tenants' companies, one Workstation with its own Holiday List, and Work Orders."""

	def __init__(self):
		self.user, self.calls = USER_PLANNER, []
		self.companies = {USER_PLANNER: COMPANY_A, USER_OTHER_TENANT: COMPANY_B}
		self.tables = {
			"Company": {
				COMPANY_A: {"name": COMPANY_A, "default_holiday_list": "HL-COMPANY"},
				COMPANY_B: {"name": COMPANY_B, "default_holiday_list": "HL-COMPANY"},
			},
			"Holiday List": {
				"HL-COMPANY": {"name": "HL-COMPANY", "holidays": []},
				"HL-WORKSTATION": {"name": "HL-WORKSTATION", "holidays": [{"holiday_date": day} for day in ["2027-10-29", *WEEKEND]]},
			},
			"Workstation": {
				WORKSTATION: {
					"name": WORKSTATION, "holiday_list": "HL-WORKSTATION", "production_capacity": 1,
					"working_hours": [
						{"start_time": "08:00:00", "end_time": "12:00:00", "enabled": 1},
						{"start_time": "13:00:00", "end_time": "17:00:00", "enabled": 1},
						{"start_time": "18:00:00", "end_time": "22:00:00", "enabled": 0},
					],
				}
			},
			"Work Order": {
				"MFG-WO-0001": _order("MFG-WO-0001", PLAN, "2027-10-25 08:00:00", "2027-10-25 12:00:00", 240),
				"MFG-WO-0002": _order("MFG-WO-0002", PLAN, "2027-10-29 08:00:00", "2027-10-29 10:00:00", 120),
			},
		}

	def _company_of(self, doctype: str, record) -> str | None:
		return record.get("name") if doctype == "Company" else record.get("company")

	def has_permission(self, doctype, ptype="read", doc=None, throw=False, **_kw):
		company = self.companies.get(self.user)
		allowed = company is not None and ptype == "read" and (doc is None or self._company_of(doctype, doc) in (None, company))
		if not allowed and throw:
			raise FakePermissionError(doctype)
		return allowed

	def get_doc(self, doctype, name):
		self.calls.append(doctype)
		row = self.tables.get(doctype, {}).get(name)
		if row is None:
			raise FakeDoesNotExistError(name)
		return TrialRecord(row)

	def get_list(self, doctype, filters=None, fields=None, **_kw):
		self.calls.append(doctype)
		rows = [row for row in self.tables.get(doctype, {}).values() if all(
			row.get(key) == cond for key, cond in (filters or {}).items() if not isinstance(cond, list)
		)]
		return [{field: row.get(field) for field in fields} for row in rows]

	def frappe_module(self) -> types.ModuleType:
		module = types.ModuleType("frappe")
		module.PermissionError, module.ValidationError, module.DoesNotExistError = FakePermissionError, FakeValidationError, FakeDoesNotExistError
		module.session, module.local = types.SimpleNamespace(user=self.user), types.SimpleNamespace(site="erp04.example.test")
		module.get_doc, module.get_list, module.has_permission = self.get_doc, self.get_list, self.has_permission
		module.get_installed_apps = lambda **_kw: ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		module.throw = _throw
		module.whitelist = lambda methods=None, allow_guest=False: (lambda fn: setattr(fn, "whitelisted", True) or fn)
		vars(module)["_"] = lambda text, context=None: text
		return module


class TestWorkstationCapacity(unittest.TestCase):
	def call_capacity(self, site: CapacityTrialSite, **params) -> dict:
		hooks = OccupancyTrialSite().bridge_hooks()
		target = hooks["app_module_actions"]["verify_workstation_capacity"]
		self.assertIn(target, hooks["website_user_allowed_methods"])
		with patch.dict(sys.modules, {"frappe": site.frappe_module()}):
			for loaded in [name for name in sys.modules if name.startswith("erpnext_bridge.")]:
				sys.modules.pop(loaded, None)
			module_name, _dot, function_name = target.rpartition(".")
			endpoint = getattr(importlib.import_module(module_name), function_name)
			self.assertTrue(endpoint.whitelisted)
			return endpoint(**{"company": COMPANY_A, "workstation": WORKSTATION, "from_date": "2027-10-25", "to_date": "2027-10-31", **params})

	def test_cc_p687_a_holidays_and_working_hours_come_from_workstation_calendar(self):
		site = CapacityTrialSite()
		before = copy.deepcopy(site.tables)
		report = self.call_capacity(site, production_plan=PLAN)

		self.assertEqual(report["calendar"]["holiday_list"], "HL-WORKSTATION")
		self.assertEqual(report["calendar"]["holiday_dates"], ["2027-10-29", *WEEKEND])
		self.assertEqual(report["calendar"]["working_hours"], [{"start": "08:00", "end": "12:00"}, {"start": "13:00", "end": "17:00"}])
		self.assertEqual((report["working_days"], report["available_hours"], report["booked_hours"]), (4, "32.00", "6.00"))
		issues = {row["work_order"]: (row["production_plan"], row["calendar_issues"]) for row in report["operations"]}
		self.assertEqual(issues, {"MFG-WO-0001": (PLAN, []), "MFG-WO-0002": (PLAN, ["holiday"])})
		self.assertEqual((report["status"], report["conflicts"], report["missing_information"]), ("complete", [], []))
		self.assertEqual(site.tables, before)

		site.tables["Workstation"][WORKSTATION].update(holiday_list=None, working_hours=[])
		fallback = self.call_capacity(site)
		self.assertEqual((fallback["calendar"]["holiday_list"], fallback["working_days"]), ("HL-COMPANY", 7))
		self.assertEqual((fallback["status"], fallback["missing_information"]), ("incomplete", ["missing_working_hours"]))

		for caller in ("Guest", USER_OTHER_TENANT):
			denied = CapacityTrialSite()
			denied.user = caller
			with self.assertRaises(FakePermissionError):
				self.call_capacity(denied)
			self.assertNotIn("Work Order", denied.calls)

	def test_cc_p687_b_same_capacity_is_not_silently_given_to_two_orders(self):
		site = CapacityTrialSite()
		site.tables["Work Order"]["MFG-WO-0003"] = _order("MFG-WO-0003", None, "2027-10-25 09:00:00", "2027-10-25 11:00:00", 120)
		report = self.call_capacity(site)

		self.assertEqual(report["status"], "conflict")
		self.assertEqual(report["conflicts"], [{"at": "2027-10-25 09:00:00", "work_orders": ["MFG-WO-0001", "MFG-WO-0003"], "running_operations": 2}])
		self.assertTrue({"Task", "Timesheet", "Employee", "ToDo", "Project"}.isdisjoint(site.calls))
		self.assertFalse({"members", "occupancy_ratio", "employee"} & set(report))

		site.tables["Workstation"][WORKSTATION]["production_capacity"] = 2
		wider = self.call_capacity(site)
		self.assertEqual((wider["status"], wider["conflicts"], wider["available_hours"]), ("complete", [], "64.00"))


if __name__ == "__main__":
	unittest.main()
