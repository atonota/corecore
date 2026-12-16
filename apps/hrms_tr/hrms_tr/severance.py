"""Calculate severance pay and the notice period pay of an ending employment.

The caller decides whether the reason of the ending gives a right to the payment.
BORC(mvp): income tax on notice pay and the wage additions of the severance base are not
calculated (docs/handoff/hrms-tr-payroll-accountant-review.md).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from hrms_tr.payroll_parameters import ZERO, ParameterSet, money
from hrms_tr.service_period import add_months, full_months, full_years

# Calendar conventions of the formula. They are not yearly legal values.
DAYS_IN_YEAR = 365
DAYS_IN_MONTH = 30
DAYS_IN_WEEK = 7


@dataclass(frozen=True)
class SeveranceResult:
	eligible: bool
	service_years: int
	remaining_days: int
	base_wage: Decimal
	gross: Decimal
	stamp_duty: Decimal
	net: Decimal
	status: str
	unverified_parameters: tuple[str, ...]


@dataclass(frozen=True)
class NoticeResult:
	service_months: int
	weeks: int
	gross: Decimal
	status: str
	unverified_parameters: tuple[str, ...]


def severance_payment(
	start: date, end: date, monthly_gross: Decimal, parameters: ParameterSet
) -> SeveranceResult:
	if monthly_gross < ZERO:
		raise ValueError("The monthly gross wage cannot be negative.")
	years = full_years(start, end)
	remaining_days = (end - add_months(start, years * 12)).days
	reader = parameters.reader()
	eligible = years >= reader.scalar("severance_minimum_service_years")
	base_wage = money(min(monthly_gross, reader.scalar("severance_pay_ceiling")))
	gross = ZERO
	if eligible:
		yearly = base_wage * reader.scalar("severance_days_per_service_year") / DAYS_IN_MONTH
		gross = yearly * (years + Decimal(remaining_days) / DAYS_IN_YEAR)
	gross = money(gross)
	stamp_duty = money(gross * reader.scalar("stamp_duty_rate"))
	return SeveranceResult(
		eligible=eligible,
		service_years=years,
		remaining_days=remaining_days,
		base_wage=base_wage,
		gross=gross,
		stamp_duty=stamp_duty,
		net=gross - stamp_duty,
		status=reader.status,
		unverified_parameters=reader.unverified,
	)


def notice_payment(start: date, end: date, monthly_gross: Decimal, parameters: ParameterSet) -> NoticeResult:
	if monthly_gross < ZERO:
		raise ValueError("The monthly gross wage cannot be negative.")
	months = full_months(start, end)
	reader = parameters.reader()
	weeks = reader.tier_value("notice_period_weeks", months)
	return NoticeResult(
		service_months=months,
		weeks=int(weeks),
		gross=money(monthly_gross / DAYS_IN_MONTH * DAYS_IN_WEEK * weeks),
		status=reader.status,
		unverified_parameters=reader.unverified,
	)
