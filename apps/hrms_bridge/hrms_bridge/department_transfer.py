# SPDX-License-Identifier: MIT
"""CC-P675: the department of an employee on a date, read from Employee Transfer records.

HRMS owns the data. A submitted Employee Transfer lists its changes in `transfer_details`
(Employee Property History rows with `fieldname`, `current` and `new`); HRMS refuses to submit a
transfer before its `transfer_date` and then writes the new department on the Employee record.

The bridge reads those records through `frappe.get_list` and `frappe.get_doc`, so Frappe applies
the session user's permissions. Only a submitted transfer dated on or before the asked date moves
the department. A draft or a later-dated transfer never changes today's answer, so it cannot widen
today's department-based access.
"""

from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime

TRANSFER_DOCTYPE = "Employee Transfer"
DEPARTMENT_FIELD = "department"


class InvalidDateError(ValueError):
	"""The asked date is not an ISO date such as 2027-01-02."""


def parse_date(raw_date: object) -> date:
	if isinstance(raw_date, datetime):
		return raw_date.date()
	if isinstance(raw_date, date):
		return raw_date
	if isinstance(raw_date, str):
		try:
			return date.fromisoformat(raw_date.strip())
		except ValueError:
			pass
	raise InvalidDateError(raw_date)


def department_history(transfers: Iterable[Mapping], employee_department: str | None) -> list[dict]:
	"""Department periods from submitted transfers, oldest first. `to_date` is exclusive.

	Without a department transfer the Employee record's department is the only period.
	"""
	changes = sorted(
		(
			(parse_date(row["transfer_date"]), str(row["name"]), detail)
			for row in transfers
			if row.get("docstatus") == 1
			for detail in row.get("transfer_details") or ()
			if detail.get("fieldname") == DEPARTMENT_FIELD
		),
		key=lambda change: change[:2],
	)
	if not changes:
		return [{"department": employee_department, "from_date": None, "to_date": None, "transfer": None}]
	periods = [{"department": changes[0][2].get("current") or None, "from_date": None, "to_date": None, "transfer": None}]
	for day, name, detail in changes:
		periods[-1]["to_date"] = day.isoformat()
		periods.append(
			{"department": detail.get("new") or None, "from_date": day.isoformat(), "to_date": None, "transfer": name}
		)
	return periods


def department_on(history: list[dict], on_date: date) -> str | None:
	"""The department of the last period that started on or before `on_date`."""
	current = history[0]["department"]
	for period in history[1:]:
		if date.fromisoformat(period["from_date"]) <= on_date:
			current = period["department"]
	return current


class DepartmentTransfers:
	"""Answer the department of one employee. Every site fact comes through the constructor."""

	def __init__(
		self,
		can_read_employee: Callable[[str], bool],
		read_transfers: Callable[[str], list[Mapping]],
		read_department: Callable[[str], str | None],
		today: Callable[[], date],
	) -> None:
		self._can_read_employee = can_read_employee
		self._read_transfers = read_transfers
		self._read_department = read_department
		self._today = today

	def employee_department(self, employee: str, on_date: object = None) -> dict:
		day = self._today() if on_date is None else parse_date(on_date)
		if not isinstance(employee, str) or not employee or self._can_read_employee(employee) is not True:
			raise PermissionError(employee)
		history = department_history(self._read_transfers(employee), self._read_department(employee))
		return {
			"employee": employee,
			"on_date": day.isoformat(),
			"department": department_on(history, day),
			"history": history,
		}


def _site_transfers(employee: str) -> list[dict]:
	import frappe

	# list-limit: the full history needs every submitted transfer of one employee, a short list.
	rows = frappe.get_list(
		TRANSFER_DOCTYPE,
		filters={"employee": employee, "docstatus": 1},
		fields=["name", "transfer_date", "docstatus"],
		order_by="transfer_date asc",
	)
	transfers = []
	for row in rows:
		details = frappe.get_doc(TRANSFER_DOCTYPE, row["name"]).transfer_details or ()
		transfers.append(
			{
				**row,
				"transfer_details": [
					{key: getattr(detail, key, None) for key in ("fieldname", "current", "new")} for detail in details
				],
			}
		)
	return transfers


def site_transfers() -> DepartmentTransfers:
	"""Build the production reader from the current site."""
	import frappe

	return DepartmentTransfers(
		lambda employee: bool(frappe.has_permission("Employee", "read", doc=employee)),
		_site_transfers,
		lambda employee: frappe.db.get_value("Employee", employee, DEPARTMENT_FIELD),
		lambda: parse_date(frappe.utils.nowdate()),
	)
