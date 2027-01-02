# SPDX-License-Identifier: MIT
"""CC-P670: Employee Checkin to Attendance through the HRMS Auto Attendance of a Shift Type.

Expected behaviour comes from task CC-P670 (Utopia HYB-HR03):

- CC-P670-A: two Employee Checkin records of a night shift become one Attendance that HRMS computes.
- CC-P670-B: a repeated delivery makes no second Attendance. A missing check-out writes no
  estimated working time.

The tests enter through the SDK path of `call_action`, like CC-P660. HRMS is not installed here, so
`FakeShiftType.process_auto_attendance` stands in for hrms/hr/doctype/shift_type/shift_type.py
(version-16): it groups the unlinked logs of one shift start and computes the hours like
`calculate_working_hours` in the strict log type mode.
"""

import unittest
from datetime import datetime
from types import SimpleNamespace

from platform_core.sdk import Registry
from platform_core.tests.test_cc_p660 import FakeThrow, hr_site, on_site

MODULE = "hrms_bridge.attendance"
STRICT = "Strictly based on Log Type in Employee Checkin"
ALTERNATING = "Alternating entries as IN and OUT during the same shift"


class FakeShiftType(SimpleNamespace):
	"""Stand-in for the HRMS Shift Type document. It writes Attendance only through its own method."""

	def check_permission(self, ptype):
		if self.site.session.user not in self.writers:
			raise PermissionError(ptype)

	def process_auto_attendance(self):
		self.site.hrms_runs += 1
		groups: dict = {}
		for log in self.site.checkins:
			if log["attendance"] is None and log["time"].hour >= 20:
				groups.setdefault((log["employee"], log["time"].date()), []).append(log)
			elif log["attendance"] is None:
				start = log["time"].date().fromordinal(log["time"].toordinal() - 1)
				groups.setdefault((log["employee"], start), []).append(log)
		for (employee, start), logs in groups.items():
			ins = [log["time"] for log in logs if log["log_type"] == "IN"]
			outs = [log["time"] for log in logs if log["log_type"] == "OUT"]
			hours = round((outs[-1] - ins[0]).total_seconds() / 3600, 2) if ins and outs else 0
			if any(row["employee"] == employee and row["attendance_date"] == start for row in self.site.attendance):
				continue
			name = f"HR-ATT-{len(self.site.attendance) + 1:04d}"
			self.site.attendance.append({"name": name, "employee": employee, "attendance_date": start,
				"working_hours": hours, "out_time": outs[-1] if outs else None})
			for log in logs:
				log["attendance"] = name


def attendance_site(mode=STRICT, auto=1, user="hr.user@ornek.test"):
	site = hr_site(user=user)
	site.checkins, site.attendance, site.hrms_runs = [], [], 0
	shift = FakeShiftType(site=site, name="Night", determine_check_in_and_check_out=mode,
		enable_auto_attendance=auto, writers=("hr.user@ornek.test",))

	def get_list(doctype, filters=None, pluck=None, limit=None):
		# The database compares the stored datetime with the delivered text, like SQL does.
		rows = [log for log in site.checkins if all(str(log.get(key)) == expected for key, expected in filters.items())]
		return [row[pluck] for row in rows][:limit]

	def get_doc(values, name=None):
		if values == "Shift Type":
			return shift
		return SimpleNamespace(insert=lambda: insert(values))

	def insert(values):
		if site.session.user == "sales.user@ornek.test":
			raise PermissionError("Employee Checkin")
		log = {**values, "name": f"EMP-CKIN-{len(site.checkins) + 1:04d}", "attendance": None}
		log["time"] = datetime.fromisoformat(log["time"])
		site.checkins.append(log)
		return SimpleNamespace(name=log["name"])

	site.get_list, site.get_doc = get_list, get_doc
	return site


def call(site, action, **params):
	with on_site(site):
		return Registry.current().check_permission(MODULE, action)(**params)


def deliver(site, time, log_type):
	return call(site, "record_checkin", employee="HR-EMP-0001", time=time, log_type=log_type, device_id="gate-1")


class TestNightShiftCheckinsMakeOneAttendance(unittest.TestCase):
	"""CC-P670-A."""

	def test_cc_p670_a_night_shift_in_and_out_become_one_hrms_attendance(self):
		site = attendance_site()
		deliver(site, "2027-01-04 22:00:00", "IN")
		deliver(site, "2027-01-05 06:00:00", "OUT")
		reply = call(site, "mark_shift_attendance", shift_type="Night")
		self.assertEqual(reply, {"shift_type": "Night", "processed": True})
		self.assertEqual(site.hrms_runs, 1)
		self.assertEqual(len(site.attendance), 1)
		row = site.attendance[0]
		self.assertEqual((row["attendance_date"].isoformat(), row["working_hours"]), ("2027-01-04", 8.0))
		self.assertEqual({log["attendance"] for log in site.checkins}, {row["name"]})

	def test_cc_p670_a_unpermitted_role_and_guest_are_refused(self):
		sales = attendance_site(user="sales.user@ornek.test")
		with self.assertRaises(PermissionError):
			deliver(sales, "2027-01-04 22:00:00", "IN")
		with self.assertRaises(PermissionError):
			call(sales, "mark_shift_attendance", shift_type="Night")
		self.assertEqual((sales.checkins, sales.hrms_runs), ([], 0))
		with self.assertRaises(PermissionError):
			call(attendance_site(user="Guest"), "mark_shift_attendance", shift_type="Night")


class TestRepeatAndMissingCheckout(unittest.TestCase):
	"""CC-P670-B."""

	def test_cc_p670_b_repeated_delivery_makes_no_second_attendance(self):
		site = attendance_site()
		first = deliver(site, "2027-01-04 22:00:00", "IN")
		again = deliver(site, "2027-01-04 22:00:00", "IN")
		self.assertEqual((first["duplicate"], again["duplicate"]), (False, True))
		self.assertEqual(first["name"], again["name"])
		deliver(site, "2027-01-05 06:00:00", "OUT")
		deliver(site, "2027-01-05 06:00:00", "OUT")
		call(site, "mark_shift_attendance", shift_type="Night")
		call(site, "mark_shift_attendance", shift_type="Night")
		self.assertEqual((len(site.checkins), len(site.attendance)), (2, 1))

	def test_cc_p670_b_missing_checkout_writes_no_estimated_hours(self):
		site = attendance_site()
		deliver(site, "2027-01-04 22:00:00", "IN")
		call(site, "mark_shift_attendance", shift_type="Night")
		self.assertEqual([log["log_type"] for log in site.checkins], ["IN"])
		self.assertEqual((site.attendance[0]["working_hours"], site.attendance[0]["out_time"]), (0, None))

	def test_cc_p670_b_alternating_mode_or_off_auto_attendance_is_refused(self):
		for mode, auto in [(ALTERNATING, 1), (STRICT, 0)]:
			with self.subTest(mode=mode, auto=auto):
				site = attendance_site(mode=mode, auto=auto)
				deliver(site, "2027-01-04 22:00:00", "IN")
				with self.assertRaises(FakeThrow):
					call(site, "mark_shift_attendance", shift_type="Night")
				self.assertEqual((site.hrms_runs, site.attendance), (0, []))
		with self.assertRaises(FakeThrow):
			deliver(attendance_site(), "2027-01-04 22:00:00", "BREAK")


if __name__ == "__main__":
	unittest.main()
