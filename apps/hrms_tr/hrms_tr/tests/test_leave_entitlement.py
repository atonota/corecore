"""Annual leave entitlement scenarios. Every value is invented test data, not a legal value."""

from datetime import date
from decimal import Decimal as D
from unittest import TestCase

from hrms_tr.leave_entitlement import annual_leave_entitlement
from hrms_tr.payroll_parameters import FINAL, PROVISIONAL, MissingParameterError, Parameter, ParameterSet

SCALARS = {
	"annual_leave_young_age_limit": "20",
	"annual_leave_senior_age_limit": "60",
	"annual_leave_age_minimum_days": "15",
}
LEAVE_TIERS = (("1", "10"), ("5", "14"), ("15", "20"))
BORN_1990 = date(1990, 6, 15)


def parameter_set(*, unverified=(), without=()):
	rows = [
		Parameter(key, D(number), verified=key not in unverified)
		for key, number in SCALARS.items()
		if key not in without
	]
	rows += [
		Parameter(
			"annual_leave_days", D(days), verified="annual_leave_days" not in unverified, threshold=D(years)
		)
		for years, days in LEAVE_TIERS
	]
	return ParameterSet(rows)


class AnnualLeaveEntitlementTest(TestCase):
	def test_days_follow_the_service_years(self):
		cases = (
			(date(2024, 12, 31), 0, "0"),
			(date(2025, 1, 1), 1, "10"),
			(date(2028, 12, 31), 4, "10"),
			(date(2029, 1, 1), 5, "14"),
			(date(2038, 12, 31), 14, "14"),
			(date(2039, 1, 1), 15, "20"),
			(date(2045, 1, 1), 21, "20"),
		)
		for on_date, years, days in cases:
			with self.subTest(on_date=on_date):
				entitlement = annual_leave_entitlement(date(2024, 1, 1), on_date, BORN_1990, parameter_set())
				self.assertEqual((entitlement.service_years, str(entitlement.days)), (years, days))

	def test_young_employee_gets_at_least_the_age_minimum(self):
		# The employee is 20 on the day of the calculation.
		entitlement = annual_leave_entitlement(
			date(2024, 1, 1), date(2025, 6, 15), date(2005, 6, 15), parameter_set()
		)
		self.assertEqual((entitlement.age, str(entitlement.days)), (20, "15"))
		# One day later in life the employee is still 20, one year later 21.
		older = annual_leave_entitlement(
			date(2024, 1, 1), date(2026, 6, 15), date(2005, 6, 15), parameter_set()
		)
		self.assertEqual((older.age, str(older.days)), (21, "10"))

	def test_senior_employee_gets_at_least_the_age_minimum(self):
		day_before = annual_leave_entitlement(
			date(2024, 1, 1), date(2025, 6, 14), date(1965, 6, 15), parameter_set()
		)
		self.assertEqual((day_before.age, str(day_before.days)), (59, "10"))
		entitlement = annual_leave_entitlement(
			date(2024, 1, 1), date(2025, 6, 15), date(1965, 6, 15), parameter_set()
		)
		self.assertEqual((entitlement.age, str(entitlement.days)), (60, "15"))

	def test_age_minimum_never_lowers_a_higher_entitlement(self):
		entitlement = annual_leave_entitlement(
			date(2005, 1, 1), date(2025, 6, 15), date(1965, 6, 15), parameter_set()
		)
		self.assertEqual((entitlement.service_years, str(entitlement.days)), (20, "20"))

	def test_age_rule_does_not_apply_before_the_first_entitlement(self):
		entitlement = annual_leave_entitlement(
			date(2025, 1, 1), date(2025, 6, 15), date(1965, 6, 15), parameter_set()
		)
		self.assertEqual(str(entitlement.days), "0")

	def test_date_before_hire_and_birth_after_hire_are_rejected(self):
		with self.assertRaises(ValueError):
			annual_leave_entitlement(date(2025, 1, 1), date(2024, 1, 1), BORN_1990, parameter_set())
		with self.assertRaises(ValueError):
			annual_leave_entitlement(date(2024, 1, 1), date(2025, 1, 1), date(2024, 6, 1), parameter_set())

	def test_unverified_value_keeps_the_entitlement_provisional(self):
		verified = annual_leave_entitlement(date(2024, 1, 1), date(2025, 1, 1), BORN_1990, parameter_set())
		self.assertEqual(verified.status, FINAL)
		for key in (*SCALARS, "annual_leave_days"):
			with self.subTest(key=key):
				entitlement = annual_leave_entitlement(
					date(2024, 1, 1), date(2025, 1, 1), BORN_1990, parameter_set(unverified={key})
				)
				self.assertEqual(entitlement.status, PROVISIONAL)
				self.assertEqual(entitlement.unverified_parameters, (key,))

	def test_missing_value_stops_the_calculation(self):
		with self.assertRaises(MissingParameterError):
			annual_leave_entitlement(
				date(2024, 1, 1),
				date(2025, 1, 1),
				BORN_1990,
				parameter_set(without={"annual_leave_age_minimum_days"}),
			)
