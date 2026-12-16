"""Calculate the yearly paid leave days an employee has earned.

The service tiers and the age rule come from the parameter set (G-108).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from hrms_tr.payroll_parameters import ZERO, ParameterSet
from hrms_tr.service_period import full_years


@dataclass(frozen=True)
class LeaveEntitlement:
	service_years: int
	age: int
	days: Decimal
	status: str
	unverified_parameters: tuple[str, ...]


def annual_leave_entitlement(
	hired_on: date, on_date: date, born_on: date, parameters: ParameterSet
) -> LeaveEntitlement:
	if born_on >= hired_on:
		raise ValueError("The birth date must be before the hiring date.")
	years = full_years(hired_on, on_date)
	age = full_years(born_on, on_date)
	reader = parameters.reader()
	days = reader.tier_value("annual_leave_days", years)
	young = age <= reader.scalar("annual_leave_young_age_limit")
	senior = age >= reader.scalar("annual_leave_senior_age_limit")
	minimum = reader.scalar("annual_leave_age_minimum_days")
	# The age rule raises an earned entitlement. It gives nothing before the first tier.
	if days > ZERO and (young or senior):
		days = max(days, minimum)
	return LeaveEntitlement(
		service_years=years,
		age=age,
		days=days,
		status=reader.status,
		unverified_parameters=reader.unverified,
	)
