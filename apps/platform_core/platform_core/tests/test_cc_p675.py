# SPDX-License-Identifier: MIT
"""CC-P675: the department of an employee is read from submitted Employee Transfer records.

Expected behaviour comes from task CC-P675 (Utopia HYB-HR08):

- CC-P675-A: on the transfer date the employee shows in the new department. The old assignment
  stays in the history.
- CC-P675-B: a transfer dated after today does not change today's department, so it cannot widen
  today's access.

The tests enter through the SDK path of `platform_core.api.app_modules.call`: the registry reads
the real `hrms_bridge/hooks.py`, checks the action, then runs it with the request parameters.
Each tenant is a local Frappe stand-in with its own Employee Transfer rows (upstream fields from
hrms/hr/doctype/employee_transfer/employee_transfer.json). No real HRMS or network is used.
"""

import unittest
from types import SimpleNamespace

from platform_core.sdk import Registry
from platform_core.tests.test_cc_p660 import PROFILE_MODULE, hr_site, on_site

ACTION = "employee_department"
HR_USER = "hr.user@ornek.test"
TODAY = "2027-01-02"


def transfer(name, employee, day, current, new, docstatus=1):
	detail = SimpleNamespace(property="Department", fieldname="department", current=current, new=new)
	return {"name": name, "employee": employee, "transfer_date": day, "docstatus": docstatus, "details": [detail]}


def transfer_site(employees, transfers, readers=(HR_USER,), user=HR_USER):
	"""One HR tenant. `employees` maps an employee to the department the Employee record holds."""
	site = hr_site(user=user)
	allowed = set(readers)

	def get_list(doctype, filters=None, fields=None, order_by=None, **_kw):
		if doctype != "Employee Transfer" or site.session.user not in allowed:
			raise PermissionError(doctype)
		rows = [row for row in transfers if all(row.get(key) == expected for key, expected in (filters or {}).items())]
		return [{field: row[field] for field in fields} for row in rows]

	def get_doc(doctype, name):
		row = next(row for row in transfers if row["name"] == name)
		return SimpleNamespace(doctype=doctype, name=name, transfer_details=row["details"])

	def has_permission(doctype, ptype="read", doc=None, **_kw):
		return site.session.user in allowed and (doctype != "Employee" or doc in employees)

	site.get_list = get_list
	site.get_doc = get_doc
	site.has_permission = has_permission
	site.db.get_value = lambda doctype, name, field: employees[name] if doctype == "Employee" else None
	site.utils = SimpleNamespace(nowdate=lambda: TODAY)
	return site


def department(site, employee, on_date=None):
	"""Run the action as `LocalModuleDispatcher.run` does: registry, permission, then the params."""
	params = {"employee": employee} if on_date is None else {"employee": employee, "on_date": on_date}
	with on_site(site):
		return Registry.current().check_permission(PROFILE_MODULE, ACTION)(**params)


class TestTransferDateMovesDepartment(unittest.TestCase):
	"""CC-P675-A."""

	def setUp(self):
		# HRMS already wrote the new department on the Employee record when it submitted the transfer.
		self.site = transfer_site(
			{"HR-EMP-0001": "Operations - ORN"},
			[transfer("HR-EMP-TRF-0001", "HR-EMP-0001", "2026-11-01", "Sales - ORN", "Operations - ORN")],
		)

	def test_cc_p675_a_transfer_date_shows_new_department_and_keeps_old_assignment(self):
		before = department(self.site, "HR-EMP-0001", "2026-10-31")
		on_day = department(self.site, "HR-EMP-0001", "2026-11-01")
		today = department(self.site, "HR-EMP-0001")

		self.assertEqual(before["department"], "Sales - ORN")
		self.assertEqual(on_day["department"], "Operations - ORN")
		self.assertEqual((today["on_date"], today["department"]), (TODAY, "Operations - ORN"))
		self.assertEqual(
			today["history"],
			[
				{"department": "Sales - ORN", "from_date": None, "to_date": "2026-11-01", "transfer": None},
				{"department": "Operations - ORN", "from_date": "2026-11-01", "to_date": None, "transfer": "HR-EMP-TRF-0001"},
			],
		)

	def test_cc_p675_a_second_tenant_and_unpermitted_role_see_no_other_data(self):
		other = transfer_site({"HR-EMP-0001": "Finance - DGR"}, [])
		self.assertEqual(department(other, "HR-EMP-0001")["department"], "Finance - DGR")
		self.assertEqual(department(self.site, "HR-EMP-0001")["department"], "Operations - ORN")

		for user in ("sales.user@ornek.test", "Guest"):
			with self.subTest(user=user):
				self.site.session.user = user
				with self.assertRaises(PermissionError):
					department(self.site, "HR-EMP-0001")
		self.site.session.user = HR_USER
		with self.assertRaises(PermissionError):
			department(self.site, "HR-EMP-9999")


class TestFutureTransferKeepsTodaysAccess(unittest.TestCase):
	"""CC-P675-B."""

	def test_cc_p675_b_future_dated_transfer_does_not_change_todays_department(self):
		site = transfer_site(
			{"HR-EMP-0002": "Sales - ORN"},
			[
				# A draft waits for its date; HRMS refuses to submit it earlier.
				transfer("HR-EMP-TRF-0002", "HR-EMP-0002", "2027-02-01", "Sales - ORN", "Management - ORN", 0),
				# A submitted row with a later date, for example from a data import.
				transfer("HR-EMP-TRF-0003", "HR-EMP-0002", "2027-01-15", "Sales - ORN", "Management - ORN"),
			],
		)
		today = department(site, "HR-EMP-0002")
		self.assertEqual(today["department"], "Sales - ORN")
		self.assertEqual(department(site, "HR-EMP-0002", "2027-01-14")["department"], "Sales - ORN")
		self.assertEqual(department(site, "HR-EMP-0002", "2027-01-15")["department"], "Management - ORN")
		self.assertNotIn("HR-EMP-TRF-0002", [period["transfer"] for period in today["history"]])

	def test_cc_p675_b_invalid_date_is_refused(self):
		site = transfer_site({"HR-EMP-0002": "Sales - ORN"}, [])
		for bad_date in ("2027-13-01", "tomorrow", 20270102):
			with self.subTest(bad_date=bad_date), self.assertRaises(Exception) as raised:
				department(site, "HR-EMP-0002", bad_date)
			self.assertIn("must be an ISO date", str(raised.exception))


if __name__ == "__main__":
	unittest.main()
