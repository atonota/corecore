# SPDX-License-Identifier: MIT
"""CC-P674: the payroll summary of the signed-in employee, read from HRMS Salary Slip.

Expected behaviour comes from task CC-P674 (Utopia HYB-HR07):

- CC-P674-A: the net amount of a trial period equals the Salary Slip that HRMS made from the
  Payroll Entry and the Salary Structure. The bridge computes no wage; it passes the source values on.
- CC-P674-B: another employee's payroll and the wage fields do not appear, in search and AI
  included. The bridge adds no search function and no AI tool, and AI cannot write payroll records.

The tests enter through the SDK path of `platform_core.api.app_modules.call_action`, with the
tenant stand-ins of the CC-P660 tests. Two tenants hold different slips. No real HRMS is used.
"""

import importlib
import unittest

from platform_core.tests.test_cc_p660 import PROFILE_MODULE, call_module, hr_site

ACTION = "payroll_summary"
SLIP_FIELDS = {"name", "employee", "employee_name", "start_date", "end_date", "payroll_entry",
	"salary_structure", "currency", "gross_pay", "total_deduction", "net_pay", "rounded_total"}


def slip(name, employee, *, net, gross, deduction, entry="HR-PRUN-2026-00001"):
	return {"name": name, "employee": employee, "employee_name": f"Name {employee}", "docstatus": 1,
		"start_date": "2026-11-01", "end_date": "2026-11-30", "payroll_entry": entry,
		"salary_structure": "Trial Monthly", "currency": "TRY", "gross_pay": gross,
		"total_deduction": deduction, "net_pay": net, "rounded_total": round(net)}


def payroll_site(slips, employees, readers=("ayse@ornek.test", "hr.user@ornek.test"), user="ayse@ornek.test"):
	"""An HR tenant whose `frappe.get_list` returns the slips the session user may read."""
	site = hr_site(
		doctypes=("Shift Assignment", "Salary Slip"),
		readers={"Shift Assignment": ("hr.user@ornek.test",), "Salary Slip": readers},
	)
	site.session.user = user
	calls = []

	def get_list(doctype, filters=None, fields=None, pluck=None, **_options):
		calls.append((doctype, dict(filters or {}), tuple(fields or ())))
		if doctype == "Employee":
			return [name for name, owner in employees.items() if owner == filters["user_id"]]
		if site.session.user not in readers:
			return []
		# Like an HR user, the stand-in ignores no filter but returns all matching rows it may read.
		rows = [row for row in slips if all(row.get(key) == expected for key, expected in filters.items())]
		return [{field: row[field] for field in fields} for row in rows]

	vars(site)["get_list"] = get_list
	site.calls = calls
	return site


EMPLOYEES = {"HR-EMP-00001": "ayse@ornek.test", "HR-EMP-00002": "mehmet@ornek.test"}
SOURCE = [
	slip("Sal Slip/HR-EMP-00001/00001", "HR-EMP-00001", net=42499.75, gross=50000.0, deduction=7500.25),
	slip("Sal Slip/HR-EMP-00002/00001", "HR-EMP-00002", net=61000.0, gross=72000.0, deduction=11000.0),
]


class TestPayrollSummaryMatchesSource(unittest.TestCase):
	"""CC-P674-A."""

	def test_cc_p674_a_net_amount_equals_payroll_entry_salary_slip(self):
		site = payroll_site(SOURCE, EMPLOYEES)
		reply = call_module(site, PROFILE_MODULE, ACTION)
		self.assertTrue(reply["available"])
		self.assertEqual(reply["employee"], "HR-EMP-00001")
		source = SOURCE[0]
		[summary] = reply["slips"]
		self.assertEqual(summary, {field: source[field] for field in SLIP_FIELDS})
		self.assertEqual(summary["net_pay"], 42499.75)
		self.assertEqual(summary["payroll_entry"], "HR-PRUN-2026-00001")
		self.assertEqual(summary["salary_structure"], "Trial Monthly")
		slip_calls = [call for call in site.calls if call[0] == "Salary Slip"]
		self.assertEqual(slip_calls[0][1], {"employee": "HR-EMP-00001", "docstatus": 1})

	def test_cc_p674_a_second_tenant_reads_only_its_own_slips(self):
		other = [slip("Sal Slip/HR-EMP-00001/00009", "HR-EMP-00001", net=1000.5, gross=1200.0, deduction=199.5,
			entry="HR-PRUN-2026-00009")]
		first = call_module(payroll_site(SOURCE, EMPLOYEES), PROFILE_MODULE, ACTION)
		second = call_module(payroll_site(other, EMPLOYEES), PROFILE_MODULE, ACTION)
		self.assertEqual([row["net_pay"] for row in first["slips"]], [42499.75])
		self.assertEqual([row["net_pay"] for row in second["slips"]], [1000.5])


class TestOtherPayrollStaysHidden(unittest.TestCase):
	"""CC-P674-B."""

	def test_cc_p674_b_hr_user_summary_never_holds_another_employee(self):
		site = payroll_site(SOURCE, {**EMPLOYEES, "HR-EMP-00003": "hr.user@ornek.test"}, user="hr.user@ornek.test")
		reply = call_module(site, PROFILE_MODULE, ACTION)
		self.assertEqual(reply["employee"], "HR-EMP-00003")
		self.assertEqual(reply["slips"], [])

	def test_cc_p674_b_unpermitted_role_unlinked_user_and_guest_see_no_wage(self):
		unpermitted = payroll_site(SOURCE, EMPLOYEES, user="mehmet@ornek.test")
		reply = call_module(unpermitted, PROFILE_MODULE, ACTION)
		self.assertEqual((reply["available"], reply["slips"]), (False, []))
		self.assertEqual(reply["reason"], "permission")
		self.assertEqual([call for call in unpermitted.calls if call[0] == "Salary Slip"], [])
		unlinked = call_module(payroll_site(SOURCE, EMPLOYEES, user="hr.user@ornek.test"), PROFILE_MODULE, ACTION)
		self.assertEqual((unlinked["reason"], unlinked["slips"]), ("no_employee", []))
		closed = payroll_site(SOURCE, EMPLOYEES)
		closed.conf["closed_app_modules"] = ["hrms"]
		self.assertEqual(call_module(closed, PROFILE_MODULE, ACTION)["slips"], [])
		guest = payroll_site(SOURCE, EMPLOYEES, user="Guest")
		with self.assertRaises(PermissionError):
			call_module(guest, PROFILE_MODULE, ACTION)

	def test_cc_p674_b_no_search_function_or_ai_tool_and_ai_cannot_write_payroll(self):
		hooks = importlib.import_module("hrms_bridge.hooks")
		for name in ("standard_queries", "ai_tools", "override_whitelisted_methods"):
			self.assertIsNone(getattr(hooks, name, None), name)
		# CC-P672 guards Employee sign-in only. A payroll or wildcard event must still fail.
		guard = "hrms_bridge.onboarding_frappe.guard_employee_sign_in"
		self.assertEqual(hooks.doc_events, {"Employee": {"before_insert": guard, "validate": guard}})
		self.assertEqual(
			hooks.ai_write_closed_doctypes,
			["Salary Slip", "Payroll Entry", "Salary Structure", "Salary Structure Assignment"],
		)
		self.assertIn(ACTION, hooks.sdk_modules[0]["actions"])


if __name__ == "__main__":
	unittest.main()
