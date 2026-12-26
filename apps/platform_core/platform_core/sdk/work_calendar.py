# SPDX-License-Identifier: MIT
"""Business days of a country: its work week, public holidays and make-up working days (CC-P261).

One "PLT Work Calendar" record holds one country and one year. It lists the weekdays that are
working days and the exception days of that year. An exception day is either a public holiday or
a make-up working day. A make-up working day is a day off in the normal week that is worked to
make up for a bridge holiday, for example a Saturday in China.

Holiday data comes from a `HolidaySource`. The core ships no source and calls no outside service.
An installed app lists its source in the `work_calendar_holiday_sources` hook. The site picks one
of them with `work_calendar_holiday_source` in its configuration. Only a hand-started command or
its HTTP endpoint imports a calendar. No scheduled job runs the import.

A day of a year without a calendar raises `MissingWorkCalendarError`. The code never guesses a
work week, so a missing year cannot silently move a due date.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

DOCTYPE = "PLT Work Calendar"
EXCEPTION_DOCTYPE = "PLT Work Calendar Exception"
HOLIDAY = "Holiday"
WORKING_DAY = "Working Day"
EXCEPTION_TYPES = (HOLIDAY, WORKING_DAY)
# DocType check fields in `date.weekday()` order: Monday is 0 and Sunday is 6.
WEEKDAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MIN_YEAR = 1900
MAX_YEAR = 2200
# The longest step `add_business_days` accepts. Ten years of working days is far beyond any due date.
MAX_DAYS = 3660
SOURCE_HOOK = "work_calendar_holiday_sources"
SOURCE_SETTING = "work_calendar_holiday_source"


class WorkCalendarError(ValueError):
	"""The calendar data is not valid."""


class MissingWorkCalendarError(LookupError):
	"""No calendar exists for this country and year."""

	def __init__(self, country: str, year: int):
		super().__init__(f"No work calendar for {country} {year}")
		self.country = country
		self.year = year


@dataclass(frozen=True, slots=True)
class CalendarException:
	"""One exception day. `kind` is "Holiday" or "Working Day"."""

	day: date
	kind: str
	description: str = ""


@dataclass(frozen=True, slots=True)
class CalendarYear:
	"""The work week and the exception days of one country in one year."""

	country: str
	year: int
	working_weekdays: frozenset[int]
	exceptions: tuple[CalendarException, ...] = ()

	def __post_init__(self):
		validate(self)

	def is_business_day(self, day: date) -> bool:
		if day.year != self.year:
			raise MissingWorkCalendarError(self.country, day.year)
		for exception in self.exceptions:
			if exception.day == day:
				return exception.kind == WORKING_DAY
		return day.weekday() in self.working_weekdays


class HolidaySource(Protocol):
	"""Gives the calendar of one country and year. Tests pass a fake source."""

	def calendar(self, country: str, year: int) -> CalendarYear:
		"""Return the calendar, or raise `MissingWorkCalendarError` when the source has none."""


class CalendarStore(Protocol):
	def load(self, country: str, year: int) -> CalendarYear | None: ...

	def save(self, calendar: CalendarYear) -> str: ...


def validate(calendar: CalendarYear) -> None:
	"""Check one calendar. The DocType controller and the import use the same rules."""
	if not isinstance(calendar.country, str) or not calendar.country.strip():
		raise WorkCalendarError("Select the country of the work calendar.")
	if isinstance(calendar.year, bool) or not isinstance(calendar.year, int):
		raise WorkCalendarError("Enter the year of the work calendar.")
	if not MIN_YEAR <= calendar.year <= MAX_YEAR:
		raise WorkCalendarError(f"The year must be from {MIN_YEAR} to {MAX_YEAR}.")
	if not calendar.working_weekdays or not calendar.working_weekdays <= frozenset(range(7)):
		raise WorkCalendarError("Select at least one working day of the week.")
	seen = set()
	for exception in calendar.exceptions:
		if not isinstance(exception.day, date) or exception.day.year != calendar.year:
			raise WorkCalendarError(f"Each exception day must fall in {calendar.year}.")
		if exception.kind not in EXCEPTION_TYPES:
			raise WorkCalendarError("An exception day is a holiday or a working day.")
		if exception.day in seen:
			raise WorkCalendarError(f"{exception.day.isoformat()} is listed more than once.")
		seen.add(exception.day)


class WorkCalendarService:
	"""Answer business day questions from the stored calendars. The store comes from the caller."""

	def __init__(self, store: CalendarStore):
		self._store = store
		self._years: dict[tuple[str, int], CalendarYear] = {}

	def calendar(self, country: str, year: int) -> CalendarYear:
		key = (country, year)
		if key not in self._years:
			found = self._store.load(country, year)
			if found is None:
				raise MissingWorkCalendarError(country, year)
			self._years[key] = found
		return self._years[key]

	def is_business_day(self, day: date, country: str) -> bool:
		_check_day(day)
		return self.calendar(country, day.year).is_business_day(day)

	def add_business_days(self, day: date, days: int, country: str) -> date:
		"""Move `days` business days forward, or backward when `days` is negative.

		The start day itself is never counted. Zero returns the start day unchanged.
		"""
		_check_day(day)
		if isinstance(days, bool) or not isinstance(days, int) or abs(days) > MAX_DAYS:
			raise WorkCalendarError(f"The number of days must be a whole number up to {MAX_DAYS}.")
		step = timedelta(days=1 if days > 0 else -1)
		remaining = abs(days)
		current = day
		while remaining:
			current += step
			if self.is_business_day(current, country):
				remaining -= 1
		return current


class WorkCalendarImport:
	"""Copy one calendar from the holiday source into the store."""

	def __init__(self, source: HolidaySource, store: CalendarStore):
		self._source = source
		self._store = store

	def run(self, country: str, year: int) -> dict:
		calendar = self._source.calendar(country, year)
		if not isinstance(calendar, CalendarYear) or (calendar.country, calendar.year) != (country, year):
			raise WorkCalendarError("The holiday source answered for another country or year.")
		name = self._store.save(calendar)
		return {
			"name": name,
			"country": country,
			"year": year,
			"working_days": [WEEKDAY_FIELDS[index] for index in sorted(calendar.working_weekdays)],
			"holidays": sum(1 for entry in calendar.exceptions if entry.kind == HOLIDAY),
			"working_day_exceptions": sum(1 for entry in calendar.exceptions if entry.kind == WORKING_DAY),
		}


def _check_day(day) -> None:
	if not isinstance(day, date):
		raise WorkCalendarError("Enter a date.")


def from_record(record: Mapping, exceptions: Iterable[Mapping]) -> CalendarYear:
	"""Build a calendar from a "PLT Work Calendar" row and its exception rows."""
	return CalendarYear(
		country=record.get("country") or "",
		year=int(record.get("year") or 0),
		working_weekdays=frozenset(
			index for index, field in enumerate(WEEKDAY_FIELDS) if int(record.get(field) or 0)
		),
		exceptions=tuple(
			CalendarException(
				day=_as_date(row.get("exception_date")),
				kind=row.get("exception_type") or "",
				description=row.get("description") or "",
			)
			for row in exceptions
		),
	)


def _as_date(stored) -> date:
	if isinstance(stored, date):
		return stored
	try:
		return date.fromisoformat(str(stored))
	except ValueError:
		raise WorkCalendarError("Enter a valid exception date.") from None


class FrappeCalendarStore:
	"""Read and write "PLT Work Calendar" records of the current site."""

	def load(self, country: str, year: int) -> CalendarYear | None:
		import frappe

		name = frappe.db.get_value(DOCTYPE, {"country": country, "year": year}, "name")
		if not name:
			return None
		doc = frappe.get_doc(DOCTYPE, name)
		return from_record(doc, doc.get("exceptions") or ())

	def save(self, calendar: CalendarYear) -> str:
		"""Create the record, or replace the work week and exception days of the existing one."""
		import frappe

		name = frappe.db.get_value(DOCTYPE, {"country": calendar.country, "year": calendar.year}, "name")
		doc = frappe.get_doc(DOCTYPE, name) if name else frappe.new_doc(DOCTYPE)
		doc.country = calendar.country
		doc.year = calendar.year
		for index, field in enumerate(WEEKDAY_FIELDS):
			setattr(doc, field, 1 if index in calendar.working_weekdays else 0)
		doc.set("exceptions", [])
		for exception in sorted(calendar.exceptions, key=lambda entry: entry.day):
			doc.append(
				"exceptions",
				{
					"exception_date": exception.day.isoformat(),
					"exception_type": exception.kind,
					"description": exception.description,
				},
			)
		doc.save() if name else doc.insert()
		return doc.name


def site_holiday_source() -> HolidaySource:
	"""The source the site chose. It must be listed by an installed app in the hook."""
	import frappe

	path = (getattr(frappe, "conf", None) or {}).get(SOURCE_SETTING)
	if not isinstance(path, str) or not path.strip() or path not in (frappe.get_hooks(SOURCE_HOOK) or []):
		raise WorkCalendarError("The site has no holiday source.")
	factory = frappe.get_attr(path)
	source = factory() if isinstance(factory, type) else factory
	if not callable(getattr(source, "calendar", None)):
		raise WorkCalendarError("The site has no holiday source.")
	return source


def import_calendar(country: str, year: int, source: HolidaySource | None = None) -> dict:
	"""Import one calendar into the site. The command and the HTTP endpoint both call this."""
	chosen = source if source is not None else site_holiday_source()
	return WorkCalendarImport(chosen, FrappeCalendarStore()).run(country, year)


def is_business_day(day: date, country: str) -> bool:
	"""True when `day` is a business day in `country`, from the site's "PLT Work Calendar"."""
	return WorkCalendarService(FrappeCalendarStore()).is_business_day(day, country)


def add_business_days(day: date, days: int, country: str) -> date:
	"""The day that is `days` business days after `day` in `country`. Negative `days` go back."""
	return WorkCalendarService(FrappeCalendarStore()).add_business_days(day, days, country)
