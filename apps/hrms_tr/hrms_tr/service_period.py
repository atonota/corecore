"""Count full years and months between two dates."""

from calendar import monthrange
from datetime import date


def add_months(start: date, months: int) -> date:
	"""Move by whole months. A day that the target month lacks becomes its last day."""
	index = start.year * 12 + start.month - 1 + months
	year, month = divmod(index, 12)
	return date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))


def full_months(start: date, end: date) -> int:
	if end < start:
		raise ValueError("The end date is before the start date.")
	months = (end.year - start.year) * 12 + end.month - start.month
	return months if add_months(start, months) <= end else months - 1


def full_years(start: date, end: date) -> int:
	return full_months(start, end) // 12
