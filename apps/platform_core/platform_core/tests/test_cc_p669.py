# SPDX-License-Identifier: MIT
"""CC-P669: assign a shift through Frappe HR (HRMS) from the SDK module `hrms_bridge.hr_profile`.

Expected behaviour comes from task CC-P669 (Utopia HYB-HR02):

- CC-P669-A: a night Shift Type (22:00-06:00) assigned for one day ends on the next day and
  stays one Shift Assignment. The same request again returns the same record.
- CC-P669-B: an overlapping assignment is refused as the HR Settings value
  `allow_multiple_shift_assignments` decides. An employee of another company cannot be chosen.

HRMS is not installed here. `FakeHrms` stands in for its Shift Assignment validation
(hrms/hr/doctype/shift_assignment/shift_assignment.py at e1cfb4c, `validate_overlapping_shifts`).
The call enters through `Registry.check_permission`, as `platform_core.api.app_modules.call` does.
"""

import unittest
from datetime import timedelta
from types import SimpleNamespace

from platform_core.sdk import Registry
from platform_core.tests.test_cc_p660 import PROFILE_MODULE, FakeThrow, hr_site, on_site


class MultipleShiftError(FakeThrow):
	pass


class OverlappingShiftError(FakeThrow):
	pass


SHIFT_TYPES = {"Night": (timedelta(hours=22), timedelta(hours=6)), "Day": (timedelta(hours=8), timedelta(hours=16))}
EMPLOYEES = {"HR-EMP-A1": "Alfa Ltd", "HR-EMP-B1": "Beta Ltd"}


class FakeHrms:
	"""The Shift Assignment store and submit validation of one tenant's HRMS."""

	def __init__(self, allow_multiple=False):
		self.allow_multiple = allow_multiple
		self.records: list[dict] = []

	def get_all(self, doctype, filters=None, pluck=None, limit=None, **_kw):
		if doctype == "User Permission":
			rows = [{"for_value": "Alfa Ltd"}] if filters.get("user") == "hr.user@ornek.test" else []
		else:
			rows = [row for row in self.records if all(row.get(key) == expected for key, expected in filters.items())]
		return [row[pluck] for row in rows][:limit] if pluck else rows[:limit]

	def get_value(self, doctype, name, fields, as_dict=False):
		if doctype == "Employee":
			return EMPLOYEES.get(name)
		start, end = SHIFT_TYPES[name]
		return SimpleNamespace(start_time=start, end_time=end)

	def get_doc(self, values):
		hrms = self

		class Doc(SimpleNamespace):
			def insert(self):
				for row in hrms.records:
					if row["employee"] == self.employee and row["start_date"] <= (self.end_date or "9999") and (
						row["end_date"] or "9999"
					) >= self.start_date:
						if not hrms.allow_multiple:
							raise MultipleShiftError("already has an active Shift Assignment")
						if _overlaps(row["shift_type"], self.shift_type):
							raise OverlappingShiftError("already has an active Shift that overlaps")
				self.name = f"HR-SHA-27-01-{len(hrms.records) + 1:05d}"
				return self

			def submit(self):
				hrms.records.append({**vars(self), "docstatus": 1, "status": "Active"})

		return Doc(**values)


def _overlaps(first, second):
	spans = []
	for name in (first, second):
		start, end = SHIFT_TYPES[name]
		spans.append((start, end + timedelta(days=1) if end <= start else end))
	return spans[0][1] > spans[1][0] and spans[0][0] < spans[1][1]


def shift_site(hrms, user="hr.user@ornek.test", creators=("hr.user@ornek.test",)):
	site = hr_site(user=user, readers={"Shift Assignment": ("hr.user@ornek.test", "hr.other@ornek.test")})
	readers = {"read": site.session.user, "create": site.session.user in creators}
	site.has_permission = lambda doctype, ptype="read", **_kw: (
		readers["create"] if ptype == "create" else site.session.user in ("hr.user@ornek.test", "hr.other@ornek.test")
	)
	site.db.get_value = hrms.get_value
	site.get_all = hrms.get_all
	site.get_doc = hrms.get_doc
	site.defaults = SimpleNamespace(get_user_default=lambda key, user=None: None)
	return site


def assign(site, **params):
	with on_site(site):
		return Registry.current().check_permission(PROFILE_MODULE, "assign_shift")(**params)


class TestNightShiftIsOneAssignment(unittest.TestCase):
	"""CC-P669-A."""

	def test_cc_p669_a_night_shift_ends_next_day_in_one_record(self):
		hrms = FakeHrms()
		site = shift_site(hrms)
		reply = assign(site, employee="HR-EMP-A1", shift_type="Night", start_date="2027-01-04")
		self.assertTrue(reply["created"])
		self.assertEqual(reply["shift_start"], "2027-01-04T22:00:00")
		self.assertEqual(reply["shift_end"], "2027-01-05T06:00:00")
		self.assertTrue(reply["overnight"])
		self.assertEqual(len(hrms.records), 1)
		self.assertEqual(hrms.records[0]["end_date"], "2027-01-04")
		self.assertEqual(hrms.records[0]["company"], "Alfa Ltd")

		again = assign(site, employee="HR-EMP-A1", shift_type="Night", start_date="2027-01-04")
		self.assertFalse(again["created"])
		self.assertEqual(again["name"], reply["name"])
		self.assertEqual(len(hrms.records), 1)

	def test_cc_p669_a_day_shift_stays_on_its_day_and_unpermitted_role_is_refused(self):
		hrms = FakeHrms()
		reply = assign(shift_site(hrms), employee="HR-EMP-A1", shift_type="Day", start_date="2027-01-04")
		self.assertEqual(reply["shift_end"], "2027-01-04T16:00:00")
		self.assertFalse(reply["overnight"])
		reader_only = shift_site(hrms, user="hr.other@ornek.test")
		with self.assertRaises(PermissionError):
			assign(reader_only, employee="HR-EMP-A1", shift_type="Day", start_date="2027-01-05")
		self.assertEqual(len(hrms.records), 1)


class TestOverlapAndCompanyBoundary(unittest.TestCase):
	"""CC-P669-B."""

	def test_cc_p669_b_overlap_follows_hr_settings(self):
		strict = FakeHrms(allow_multiple=False)
		assign(shift_site(strict), employee="HR-EMP-A1", shift_type="Night", start_date="2027-01-04")
		with self.assertRaises(MultipleShiftError):
			assign(shift_site(strict), employee="HR-EMP-A1", shift_type="Day", start_date="2027-01-04")
		self.assertEqual(len(strict.records), 1)

		relaxed = FakeHrms(allow_multiple=True)
		assign(shift_site(relaxed), employee="HR-EMP-A1", shift_type="Night", start_date="2027-01-04")
		second = assign(shift_site(relaxed), employee="HR-EMP-A1", shift_type="Day", start_date="2027-01-04")
		self.assertTrue(second["created"])
		with self.assertRaises(OverlappingShiftError):
			assign(shift_site(relaxed), employee="HR-EMP-A1", shift_type="Night", start_date="2027-01-04",
				end_date="2027-01-05")
		self.assertEqual(len(relaxed.records), 2)

	def test_cc_p669_b_employee_of_another_company_cannot_be_chosen(self):
		hrms = FakeHrms()
		for employee in ("HR-EMP-B1", "HR-EMP-MISSING"):
			with self.subTest(employee=employee), self.assertRaises(PermissionError):
				assign(shift_site(hrms), employee=employee, shift_type="Night", start_date="2027-01-04")
		self.assertEqual(hrms.records, [])


if __name__ == "__main__":
	unittest.main()
