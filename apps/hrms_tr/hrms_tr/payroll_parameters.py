"""Hold the legal values of a payroll period and report which of them are unverified.

The code keeps only the formulas. Every legal number comes from a parameter set (G-108).
This module needs no site, so the scenario tests run without Frappe.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

FINAL = "Final"
PROVISIONAL = "Provisional"
VERIFIED = "Verified"
UNVERIFIED = "Unverified"
STATUSES = (UNVERIFIED, VERIFIED)

# One value per parameter set.
SCALAR_KEYS = frozenset(
	{
		"social_security_employee_rate",
		"unemployment_employee_rate",
		"social_security_employer_rate",
		"unemployment_employer_rate",
		"social_security_base_floor",
		"social_security_base_ceiling",
		"stamp_duty_rate",
		"minimum_wage_gross",
		"severance_pay_ceiling",
		"severance_minimum_service_years",
		"severance_days_per_service_year",
		"annual_leave_young_age_limit",
		"annual_leave_senior_age_limit",
		"annual_leave_age_minimum_days",
	}
)
# One value per threshold. The threshold is the lower bound of the tier.
# income_tax_rate: cumulative tax base. notice_period_weeks: full service months.
# annual_leave_days: full service years.
TIERED_KEYS = frozenset({"income_tax_rate", "notice_period_weeks", "annual_leave_days"})

CENT = Decimal("0.01")
ZERO = Decimal(0)


def money(amount: Decimal) -> Decimal:
	"""Round an amount half up to two places."""
	return amount.quantize(CENT, rounding=ROUND_HALF_UP)


class ParameterError(ValueError):
	"""A parameter row breaks a rule. `code` names the rule for the caller's message."""

	def __init__(self, code: str, key: str):
		super().__init__(f"{code}: {key}")
		self.code = code
		self.key = key


class MissingParameterError(LookupError):
	def __init__(self, key: str):
		super().__init__(f"The parameter set has no value for {key}.")
		self.key = key


@dataclass(frozen=True)
class Parameter:
	key: str
	number: Decimal
	verified: bool
	threshold: Decimal = ZERO


class ParameterSet:
	def __init__(self, parameters: Iterable[Parameter]):
		self._rows: dict[str, dict[Decimal, Parameter]] = {}
		for parameter in parameters:
			if parameter.key not in SCALAR_KEYS and parameter.key not in TIERED_KEYS:
				raise ParameterError("unknown_key", parameter.key)
			if parameter.number < ZERO or parameter.threshold < ZERO:
				raise ParameterError("negative", parameter.key)
			if parameter.key in SCALAR_KEYS and parameter.threshold != ZERO:
				raise ParameterError("threshold_on_scalar", parameter.key)
			tiers = self._rows.setdefault(parameter.key, {})
			if parameter.threshold in tiers:
				raise ParameterError("duplicate", parameter.key)
			tiers[parameter.threshold] = parameter

	def reader(self) -> "ParameterReader":
		"""Open one reader per calculation. It remembers the unverified values it handed out."""
		return ParameterReader(self._rows)


class ParameterReader:
	def __init__(self, rows: dict[str, dict[Decimal, Parameter]]):
		self._rows = rows
		self._unverified: set[str] = set()

	def _read(self, key: str) -> list[Parameter]:
		tiers = self._rows.get(key)
		if not tiers:
			raise MissingParameterError(key)
		rows = [tiers[threshold] for threshold in sorted(tiers)]
		# One unverified tier makes the whole table unverified.
		if not all(row.verified for row in rows):
			self._unverified.add(key)
		return rows

	def scalar(self, key: str) -> Decimal:
		if key not in SCALAR_KEYS:
			raise ParameterError("unknown_key", key)
		return self._read(key)[0].number

	def tiers(self, key: str) -> tuple[tuple[Decimal, Decimal], ...]:
		if key not in TIERED_KEYS:
			raise ParameterError("unknown_key", key)
		return tuple((row.threshold, row.number) for row in self._read(key))

	def tier_value(self, key: str, amount: Decimal | int) -> Decimal:
		"""Return the value of the highest tier that starts at or below `amount`, else zero."""
		found = ZERO
		for threshold, tier in self.tiers(key):
			if threshold <= amount:
				found = tier
		return found

	@property
	def unverified(self) -> tuple[str, ...]:
		return tuple(sorted(self._unverified))

	@property
	def status(self) -> str:
		"""A result is final only when every value it used is verified."""
		return PROVISIONAL if self._unverified else FINAL
