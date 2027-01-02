# SPDX-License-Identifier: MIT
"""CC-P669: assign a Frappe HR shift to an employee of the user's own company.

HRMS stays the only owner of the record. The bridge writes one Shift Assignment through
`frappe.get_doc(...).insert()` and `submit()`, so HRMS `ShiftAssignment.validate` refuses an
overlap as the HR Settings value `allow_multiple_shift_assignments` decides
(hrms/hr/doctype/shift_assignment/shift_assignment.py, `validate_overlapping_shifts`).

The bridge adds two things HRMS does not give a module caller:

- the same request returns the existing active assignment instead of opening a second one,
- the employee must belong to one of the user's companies ("Company" user permissions and the
  default company, as in `platform_core.access.panel_reports.user_companies`).

A night Shift Type ends on the next day, the same rule as HRMS `has_overlapping_timings`.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta

SHIFT_DOCTYPE = "Shift Assignment"


class ShiftDesk:
	"""Assign shifts. Every site fact comes through the constructor."""

	def __init__(
		self,
		employee_company: Callable[[str], str | None],
		user_companies: Callable[[], list[str] | None],
		shift_times: Callable[[str], tuple[timedelta, timedelta]],
		find_active: Callable[[dict], str | None],
		submit: Callable[[dict], str],
	) -> None:
		self._employee_company = employee_company
		self._user_companies = user_companies
		self._shift_times = shift_times
		self._find_active = find_active
		self._submit = submit

	def assign(self, employee: str, shift_type: str, start_date: str, end_date: str | None = None) -> dict:
		company = self._employee_company(employee) if isinstance(employee, str) and employee else None
		allowed = self._user_companies()
		if not company or (allowed is not None and company not in allowed):
			raise PermissionError(employee)
		day = date.fromisoformat(start_date)
		end_date = end_date or start_date
		start_time, end_time = self._shift_times(shift_type)
		shift_start = datetime.combine(day, datetime.min.time()) + start_time
		shift_end = datetime.combine(day, datetime.min.time()) + end_time
		if end_time <= start_time:
			shift_end += timedelta(days=1)
		values = {"employee": employee, "shift_type": shift_type, "start_date": start_date, "end_date": end_date}
		name = self._find_active(values)
		created = name is None
		if created:
			name = self._submit({**values, "company": company})
		return {
			"name": name,
			"created": created,
			**values,
			"shift_start": shift_start.isoformat(),
			"shift_end": shift_end.isoformat(),
			"overnight": shift_end.date() > day,
		}


def _user_companies() -> list[str] | None:
	import frappe

	user = frappe.session.user
	if user == "Administrator":
		return None
	# list-limit: one user's own company permissions; a cut list could refuse an allowed employee.
	companies = frappe.get_all("User Permission", filters={"user": user, "allow": "Company"}, pluck="for_value")
	default = frappe.defaults.get_user_default("Company", user)
	return [name for name in [*companies, default] if name]


def _shift_times(shift_type: str) -> tuple[timedelta, timedelta]:
	import frappe

	row = frappe.db.get_value("Shift Type", shift_type, ["start_time", "end_time"], as_dict=True)
	if not row:
		frappe.throw(frappe._("Shift Type {0} does not exist.").format(shift_type), frappe.ValidationError)
	return row.start_time, row.end_time


def _find_active(values: dict) -> str | None:
	import frappe

	names = frappe.get_all(SHIFT_DOCTYPE, filters={**values, "docstatus": 1, "status": "Active"}, pluck="name", limit=1)
	return names[0] if names else None


def _submit(values: dict) -> str:
	import frappe

	doc = frappe.get_doc({"doctype": SHIFT_DOCTYPE, **values}).insert()
	doc.submit()
	return doc.name


def site_desk() -> ShiftDesk:
	"""Build the production desk from the current site."""
	import frappe

	return ShiftDesk(
		lambda employee: frappe.db.get_value("Employee", employee, "company"),
		_user_companies,
		_shift_times,
		_find_active,
		_submit,
	)
