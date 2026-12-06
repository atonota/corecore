"""Monthly payroll scenarios. Every value is invented test data, not a legal value."""

from decimal import Decimal as D
from unittest import TestCase

from hrms_tr.payroll import PayrollInput, calculate
from hrms_tr.payroll_parameters import (
	FINAL,
	PROVISIONAL,
	MissingParameterError,
	Parameter,
	ParameterSet,
)

# Round invented numbers keep the expected results easy to check by hand.
SCALARS = {
	"social_security_employee_rate": "0.10",
	"unemployment_employee_rate": "0.02",
	"social_security_employer_rate": "0.20",
	"unemployment_employer_rate": "0.04",
	"social_security_base_floor": "1000",
	"social_security_base_ceiling": "5000",
	"stamp_duty_rate": "0.01",
	"minimum_wage_gross": "1000",
}
INCOME_TAX_TIERS = (("0", "0.10"), ("10000", "0.20"))


def parameter_set(*, unverified=(), without=()):
	rows = [
		Parameter(key, D(number), verified=key not in unverified)
		for key, number in SCALARS.items()
		if key not in without
	]
	rows += [
		Parameter(
			"income_tax_rate", D(rate), verified="income_tax_rate" not in unverified, threshold=D(start)
		)
		for start, rate in INCOME_TAX_TIERS
	]
	# The payroll calculation does not read this value.
	rows.append(
		Parameter("severance_pay_ceiling", D("4000"), verified="severance_pay_ceiling" not in unverified)
	)
	return ParameterSet(rows)


def amounts(payslip, *names):
	return {name: str(getattr(payslip, name)) for name in names}


class MonthlyPayrollScenarioTest(TestCase):
	def test_wage_between_floor_and_ceiling(self):
		payslip = calculate(PayrollInput(gross=D("3000")), parameter_set())
		self.assertEqual(
			amounts(
				payslip,
				"social_security_base",
				"social_security_employee",
				"unemployment_employee",
				"income_tax_base",
				"income_tax_before_exemption",
				"income_tax_exemption",
				"income_tax",
				"stamp_duty_before_exemption",
				"stamp_duty_exemption",
				"stamp_duty",
				"net",
				"social_security_employer",
				"unemployment_employer",
				"employer_cost",
			),
			{
				"social_security_base": "3000.00",
				"social_security_employee": "300.00",
				"unemployment_employee": "60.00",
				"income_tax_base": "2640.00",
				"income_tax_before_exemption": "264.00",
				"income_tax_exemption": "88.00",
				"income_tax": "176.00",
				"stamp_duty_before_exemption": "30.00",
				"stamp_duty_exemption": "10.00",
				"stamp_duty": "20.00",
				"net": "2444.00",
				"social_security_employer": "600.00",
				"unemployment_employer": "120.00",
				"employer_cost": "3720.00",
			},
		)

	def test_wage_above_the_ceiling_pays_premium_on_the_ceiling(self):
		payslip = calculate(PayrollInput(gross=D("8000")), parameter_set())
		self.assertEqual(
			amounts(payslip, "social_security_base", "social_security_employee", "unemployment_employee"),
			{
				"social_security_base": "5000.00",
				"social_security_employee": "500.00",
				"unemployment_employee": "100.00",
			},
		)
		self.assertEqual(
			amounts(payslip, "income_tax_base", "income_tax", "stamp_duty", "net", "employer_cost"),
			{
				"income_tax_base": "7400.00",
				"income_tax": "652.00",
				"stamp_duty": "70.00",
				"net": "6678.00",
				"employer_cost": "9200.00",
			},
		)

	def test_cumulative_base_crosses_into_the_next_tax_bracket(self):
		payslip = calculate(
			PayrollInput(
				gross=D("3000"),
				cumulative_tax_base=D("9000"),
				cumulative_minimum_wage_tax_base=D("8800"),
			),
			parameter_set(),
		)
		self.assertEqual(
			amounts(payslip, "income_tax_before_exemption", "income_tax_exemption", "income_tax", "net"),
			{
				"income_tax_before_exemption": "428.00",
				"income_tax_exemption": "88.00",
				"income_tax": "340.00",
				"net": "2280.00",
			},
		)

	def test_minimum_wage_exemption_also_crosses_the_bracket(self):
		payslip = calculate(
			PayrollInput(
				gross=D("3000"),
				cumulative_tax_base=D("12000"),
				cumulative_minimum_wage_tax_base=D("9500"),
			),
			parameter_set(),
		)
		self.assertEqual(
			amounts(payslip, "income_tax_before_exemption", "income_tax_exemption", "income_tax"),
			{
				"income_tax_before_exemption": "528.00",
				"income_tax_exemption": "126.00",
				"income_tax": "402.00",
			},
		)

	def test_minimum_wage_earner_pays_no_income_tax_or_stamp_duty(self):
		payslip = calculate(PayrollInput(gross=D("1000")), parameter_set())
		self.assertEqual(
			amounts(payslip, "income_tax", "stamp_duty", "net"),
			{"income_tax": "0.00", "stamp_duty": "0.00", "net": "880.00"},
		)

	def test_each_amount_is_rounded_half_up_to_two_places(self):
		payslip = calculate(PayrollInput(gross=D("1234.56")), parameter_set())
		self.assertEqual(
			amounts(
				payslip,
				"social_security_employee",
				"unemployment_employee",
				"income_tax_base",
				"income_tax",
				"stamp_duty",
				"net",
				"social_security_employer",
				"unemployment_employer",
				"employer_cost",
			),
			{
				"social_security_employee": "123.46",
				"unemployment_employee": "24.69",
				"income_tax_base": "1086.41",
				"income_tax": "20.64",
				"stamp_duty": "2.35",
				"net": "1063.42",
				"social_security_employer": "246.91",
				"unemployment_employer": "49.38",
				"employer_cost": "1530.85",
			},
		)

	def test_wage_below_the_floor_is_rejected(self):
		# A part-month payroll is not supported. It would need the worked day count.
		for gross in ("999.99", "0", "-1"):
			with self.subTest(gross=gross), self.assertRaises(ValueError):
				calculate(PayrollInput(gross=D(gross)), parameter_set())

	def test_negative_cumulative_base_is_rejected(self):
		with self.assertRaises(ValueError):
			calculate(PayrollInput(gross=D("3000"), cumulative_tax_base=D("-1")), parameter_set())


class PayrollStatusTest(TestCase):
	def test_payroll_is_final_only_when_every_used_value_is_verified(self):
		payslip = calculate(PayrollInput(gross=D("3000")), parameter_set())
		self.assertEqual(payslip.status, FINAL)
		self.assertEqual(payslip.unverified_parameters, ())

	def test_one_unverified_value_keeps_the_payroll_provisional(self):
		for key in (*SCALARS, "income_tax_rate"):
			with self.subTest(key=key):
				payslip = calculate(PayrollInput(gross=D("3000")), parameter_set(unverified={key}))
				self.assertEqual(payslip.status, PROVISIONAL)
				self.assertNotEqual(payslip.status, FINAL)
				self.assertEqual(payslip.unverified_parameters, (key,))

	def test_unverified_values_are_listed_in_order(self):
		payslip = calculate(
			PayrollInput(gross=D("3000")),
			parameter_set(unverified={"stamp_duty_rate", "income_tax_rate", "minimum_wage_gross"}),
		)
		self.assertEqual(payslip.status, PROVISIONAL)
		self.assertEqual(
			payslip.unverified_parameters, ("income_tax_rate", "minimum_wage_gross", "stamp_duty_rate")
		)

	def test_unverified_value_of_another_calculation_does_not_change_the_status(self):
		payslip = calculate(
			PayrollInput(gross=D("3000")), parameter_set(unverified={"severance_pay_ceiling"})
		)
		self.assertEqual(payslip.status, FINAL)

	def test_one_unverified_bracket_marks_the_whole_tax_table(self):
		rows = [Parameter(key, D(number), verified=True) for key, number in SCALARS.items()]
		rows.append(Parameter("income_tax_rate", D("0.10"), verified=True, threshold=D("0")))
		rows.append(Parameter("income_tax_rate", D("0.20"), verified=False, threshold=D("10000")))
		payslip = calculate(PayrollInput(gross=D("3000")), ParameterSet(rows))
		self.assertEqual(payslip.status, PROVISIONAL)
		self.assertEqual(payslip.unverified_parameters, ("income_tax_rate",))

	def test_missing_value_stops_the_calculation(self):
		for key in SCALARS:
			with self.subTest(key=key), self.assertRaises(MissingParameterError) as raised:
				calculate(PayrollInput(gross=D("3000")), parameter_set(without={key}))
			self.assertIn(key, str(raised.exception))

	def test_tax_table_must_start_at_zero(self):
		rows = [Parameter(key, D(number), verified=True) for key, number in SCALARS.items()]
		rows.append(Parameter("income_tax_rate", D("0.20"), verified=True, threshold=D("10000")))
		with self.assertRaises(ValueError):
			calculate(PayrollInput(gross=D("3000")), ParameterSet(rows))


class ParameterSetTest(TestCase):
	def test_unknown_key_is_rejected(self):
		with self.assertRaises(ValueError):
			ParameterSet([Parameter("made_up_key", D("1"), verified=True)])

	def test_duplicate_row_is_rejected(self):
		row = Parameter("stamp_duty_rate", D("0.01"), verified=True)
		with self.assertRaises(ValueError):
			ParameterSet([row, row])

	def test_scalar_key_takes_no_threshold_and_tiered_key_takes_many(self):
		with self.assertRaises(ValueError):
			ParameterSet([Parameter("stamp_duty_rate", D("0.01"), verified=True, threshold=D("5"))])
		ParameterSet(
			[
				Parameter("income_tax_rate", D("0.1"), verified=True, threshold=D("0")),
				Parameter("income_tax_rate", D("0.2"), verified=True, threshold=D("10")),
			]
		)

	def test_negative_value_is_rejected(self):
		with self.assertRaises(ValueError):
			ParameterSet([Parameter("stamp_duty_rate", D("-0.01"), verified=True)])
