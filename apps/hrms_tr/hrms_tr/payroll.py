"""Calculate one full-month payroll from gross to net.

Every legal value comes from the parameter set. A result is final only with verified values.
BORC(mvp): part-month work, overtime, benefits, incentives and special employee statuses are
not calculated. The accountant confirms the formula before the first real payroll
(docs/handoff/hrms-tr-payroll-accountant-review.md).
"""

from dataclasses import dataclass
from decimal import Decimal

from hrms_tr.payroll_parameters import ZERO, ParameterReader, ParameterSet, money


@dataclass(frozen=True)
class PayrollInput:
	gross: Decimal
	# Income tax base of the earlier months of the same calendar year.
	cumulative_tax_base: Decimal = ZERO
	# The same sum for a minimum wage earner. The caller keeps it, since the wage can change in a year.
	cumulative_minimum_wage_tax_base: Decimal = ZERO


@dataclass(frozen=True)
class PayrollResult:
	gross: Decimal
	social_security_base: Decimal
	social_security_employee: Decimal
	unemployment_employee: Decimal
	income_tax_base: Decimal
	income_tax_before_exemption: Decimal
	income_tax_exemption: Decimal
	income_tax: Decimal
	stamp_duty_before_exemption: Decimal
	stamp_duty_exemption: Decimal
	stamp_duty: Decimal
	net: Decimal
	social_security_employer: Decimal
	unemployment_employer: Decimal
	employer_cost: Decimal
	status: str
	unverified_parameters: tuple[str, ...]


def bracket_tax(reader: ParameterReader, cumulative_base: Decimal, base: Decimal) -> Decimal:
	"""Tax the part of the yearly base that this month adds."""
	tiers = reader.tiers("income_tax_rate")
	if tiers[0][0] != ZERO:
		raise ValueError("The income tax table must start at zero.")
	start, end = cumulative_base, cumulative_base + base
	tax = ZERO
	for index, (lower, rate) in enumerate(tiers):
		upper = tiers[index + 1][0] if index + 1 < len(tiers) else end
		taxed = min(end, upper) - max(start, lower)
		if taxed > ZERO:
			tax += taxed * rate
	return money(tax)


def calculate(payroll: PayrollInput, parameters: ParameterSet) -> PayrollResult:
	reader = parameters.reader()
	floor = reader.scalar("social_security_base_floor")
	if payroll.gross < floor:
		raise ValueError("The gross wage is below the social security base floor of a full month.")
	if payroll.cumulative_tax_base < ZERO or payroll.cumulative_minimum_wage_tax_base < ZERO:
		raise ValueError("A cumulative tax base cannot be negative.")
	gross = money(payroll.gross)
	employee_rate = reader.scalar("social_security_employee_rate")
	unemployment_rate = reader.scalar("unemployment_employee_rate")

	base = money(min(gross, reader.scalar("social_security_base_ceiling")))
	social_security_employee = money(base * employee_rate)
	unemployment_employee = money(base * unemployment_rate)

	income_tax_base = gross - social_security_employee - unemployment_employee
	tax_before_exemption = bracket_tax(reader, payroll.cumulative_tax_base, income_tax_base)
	# The exemption is the tax a minimum wage earner would pay in the same month.
	minimum_wage = reader.scalar("minimum_wage_gross")
	minimum_wage_tax_base = (
		minimum_wage - money(minimum_wage * employee_rate) - money(minimum_wage * unemployment_rate)
	)
	tax_exemption = min(
		tax_before_exemption,
		bracket_tax(reader, payroll.cumulative_minimum_wage_tax_base, minimum_wage_tax_base),
	)
	income_tax = tax_before_exemption - tax_exemption

	stamp_rate = reader.scalar("stamp_duty_rate")
	stamp_before_exemption = money(gross * stamp_rate)
	stamp_exemption = min(stamp_before_exemption, money(minimum_wage * stamp_rate))
	stamp_duty = stamp_before_exemption - stamp_exemption

	social_security_employer = money(base * reader.scalar("social_security_employer_rate"))
	unemployment_employer = money(base * reader.scalar("unemployment_employer_rate"))
	return PayrollResult(
		gross=gross,
		social_security_base=base,
		social_security_employee=social_security_employee,
		unemployment_employee=unemployment_employee,
		income_tax_base=income_tax_base,
		income_tax_before_exemption=tax_before_exemption,
		income_tax_exemption=tax_exemption,
		income_tax=income_tax,
		stamp_duty_before_exemption=stamp_before_exemption,
		stamp_duty_exemption=stamp_exemption,
		stamp_duty=stamp_duty,
		net=gross - social_security_employee - unemployment_employee - income_tax - stamp_duty,
		social_security_employer=social_security_employer,
		unemployment_employer=unemployment_employer,
		employer_cost=gross + social_security_employer + unemployment_employer,
		status=reader.status,
		unverified_parameters=reader.unverified,
	)
