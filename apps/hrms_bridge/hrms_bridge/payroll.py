# SPDX-License-Identifier: MIT
"""CC-P674: the payroll summary of the signed-in employee, read from HRMS Salary Slip.

HRMS computes the slip from the Payroll Entry and the Salary Structure. The bridge computes no
wage and applies no payroll rule: it passes the submitted slip values on unchanged.

Only the session user's own Employee is read. Rows come through `frappe.get_list`, which applies
DocType permissions and user permissions, and every row of another employee is dropped as well.
So an HR user who may read all slips still sees only their own payroll here.
"""

from collections.abc import Callable

from hrms_bridge.profile import HrmsProfile

SALARY_SLIP = "Salary Slip"
# Fields of hrms/payroll/doctype/salary_slip/salary_slip.json that the summary shows.
SUMMARY_FIELDS = ("name", "employee", "employee_name", "start_date", "end_date", "payroll_entry",
	"salary_structure", "currency", "gross_pay", "total_deduction", "net_pay", "rounded_total")
# The latest twelve submitted slips, one year of monthly payroll.
SUMMARY_LIMIT = 12


class PayrollSummary:
	"""Build the payroll summary. Every site fact comes through the constructor."""

	def __init__(
		self,
		profile: HrmsProfile,
		session_user: Callable[[], str],
		own_employees: Callable[[str], list[str]],
		submitted_slips: Callable[[str], list[dict]],
	) -> None:
		self._profile = profile
		self._session_user = session_user
		self._own_employees = own_employees
		self._submitted_slips = submitted_slips

	def summary(self) -> dict:
		access = self._profile.doctype_access(SALARY_SLIP, "hrms")
		if access != "open":
			return _empty(access)
		employees = self._own_employees(self._session_user())
		if len(employees) != 1:
			return _empty("no_employee")
		employee = employees[0]
		slips = [
			{field: row.get(field) for field in SUMMARY_FIELDS}
			for row in self._submitted_slips(employee)
			if row.get("employee") == employee
		]
		return {"available": True, "reason": None, "employee": employee, "slips": slips}


def _empty(reason: str) -> dict:
	return {"available": False, "reason": reason, "employee": None, "slips": []}


def _own_employees(user: str) -> list[str]:
	import frappe

	return frappe.get_list("Employee", filters={"user_id": user}, pluck="name", limit_page_length=2)


def _submitted_slips(employee: str) -> list[dict]:
	import frappe

	return frappe.get_list(
		SALARY_SLIP,
		filters={"employee": employee, "docstatus": 1},
		fields=list(SUMMARY_FIELDS),
		order_by="end_date desc, name desc",
		limit_page_length=SUMMARY_LIMIT,
	)


def site_summary(profile: HrmsProfile, session_user: Callable[[], str]) -> PayrollSummary:
	"""Build the production summary from the current site."""
	return PayrollSummary(profile, session_user, _own_employees, _submitted_slips)
