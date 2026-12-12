"""Severance and notice scenarios. Every value is invented test data, not a legal value."""

from datetime import date
from decimal import Decimal as D
from unittest import TestCase

from hrms_tr.payroll_parameters import FINAL, PROVISIONAL, Parameter, ParameterSet
from hrms_tr.severance import notice_payment, severance_payment

SCALARS = {
	"severance_pay_ceiling": "4000",
	"severance_minimum_service_years": "1",
	"severance_days_per_service_year": "30",
	"stamp_duty_rate": "0.01",
}
NOTICE_TIERS = (("0", "1"), ("6", "2"), ("12", "3"))


def parameter_set(*, unverified=()):
	rows = [Parameter(key, D(number), verified=key not in unverified) for key, number in SCALARS.items()]
	rows += [
		Parameter(
			"notice_period_weeks",
			D(weeks),
			verified="notice_period_weeks" not in unverified,
			threshold=D(months),
		)
		for months, weeks in NOTICE_TIERS
	]
	return ParameterSet(rows)


class SeverancePaymentTest(TestCase):
	def test_three_full_years(self):
		payment = severance_payment(date(2020, 1, 1), date(2023, 1, 1), D("3000"), parameter_set())
		self.assertTrue(payment.eligible)
		self.assertEqual((payment.service_years, payment.remaining_days), (3, 0))
		self.assertEqual(
			(str(payment.gross), str(payment.stamp_duty), str(payment.net)), ("9000.00", "90.00", "8910.00")
		)

	def test_remaining_days_are_paid_in_proportion(self):
		payment = severance_payment(date(2020, 1, 1), date(2023, 7, 2), D("3000"), parameter_set())
		self.assertEqual((payment.service_years, payment.remaining_days), (3, 182))
		self.assertEqual(
			(str(payment.gross), str(payment.stamp_duty), str(payment.net)),
			("10495.89", "104.96", "10390.93"),
		)

	def test_wage_above_the_ceiling_is_capped(self):
		payment = severance_payment(date(2020, 1, 1), date(2023, 1, 1), D("6000"), parameter_set())
		self.assertEqual(str(payment.base_wage), "4000.00")
		self.assertEqual((str(payment.gross), str(payment.net)), ("12000.00", "11880.00"))

	def test_service_below_the_minimum_gets_nothing(self):
		payment = severance_payment(date(2022, 6, 1), date(2023, 1, 1), D("3000"), parameter_set())
		self.assertFalse(payment.eligible)
		self.assertEqual((str(payment.gross), str(payment.net)), ("0.00", "0.00"))

	def test_exactly_the_minimum_service_is_eligible(self):
		payment = severance_payment(date(2022, 1, 1), date(2023, 1, 1), D("3000"), parameter_set())
		self.assertTrue(payment.eligible)
		self.assertEqual(str(payment.gross), "3000.00")
		self.assertFalse(
			severance_payment(date(2022, 1, 2), date(2023, 1, 1), D("3000"), parameter_set()).eligible
		)

	def test_leap_day_start_uses_the_last_day_of_february(self):
		payment = severance_payment(date(2020, 2, 29), date(2023, 2, 28), D("3000"), parameter_set())
		self.assertEqual((payment.service_years, payment.remaining_days), (3, 0))

	def test_end_before_start_and_negative_wage_are_rejected(self):
		with self.assertRaises(ValueError):
			severance_payment(date(2023, 1, 1), date(2022, 1, 1), D("3000"), parameter_set())
		with self.assertRaises(ValueError):
			severance_payment(date(2020, 1, 1), date(2023, 1, 1), D("-1"), parameter_set())

	def test_unverified_ceiling_keeps_the_result_provisional(self):
		verified = severance_payment(date(2020, 1, 1), date(2023, 1, 1), D("3000"), parameter_set())
		self.assertEqual(verified.status, FINAL)
		payment = severance_payment(
			date(2020, 1, 1), date(2023, 1, 1), D("3000"), parameter_set(unverified={"severance_pay_ceiling"})
		)
		self.assertEqual(payment.status, PROVISIONAL)
		self.assertEqual(payment.unverified_parameters, ("severance_pay_ceiling",))


class NoticePaymentTest(TestCase):
	def test_notice_weeks_follow_the_service_months(self):
		cases = (
			(date(2023, 1, 1), date(2023, 6, 30), 1, "700.00"),
			(date(2023, 1, 1), date(2023, 7, 1), 2, "1400.00"),
			(date(2023, 1, 1), date(2023, 12, 31), 2, "1400.00"),
			(date(2023, 1, 1), date(2024, 1, 1), 3, "2100.00"),
			(date(2015, 1, 1), date(2024, 1, 1), 3, "2100.00"),
		)
		for start, end, weeks, gross in cases:
			with self.subTest(end=end, start=start):
				payment = notice_payment(start, end, D("3000"), parameter_set())
				self.assertEqual((payment.weeks, str(payment.gross)), (weeks, gross))

	def test_unverified_notice_table_keeps_the_result_provisional(self):
		self.assertEqual(
			notice_payment(date(2023, 1, 1), date(2024, 1, 1), D("3000"), parameter_set()).status, FINAL
		)
		payment = notice_payment(
			date(2023, 1, 1), date(2024, 1, 1), D("3000"), parameter_set(unverified={"notice_period_weeks"})
		)
		self.assertEqual(payment.status, PROVISIONAL)
		self.assertEqual(payment.unverified_parameters, ("notice_period_weeks",))
