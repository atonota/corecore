# SPDX-License-Identifier: MIT
"""CC-P261: business days come from a country's work week, holidays and make-up working days.

Expected behaviour comes from task CC-P261:

- CC-P261-A: a country works from Sunday to Thursday. A Friday is not a business day.
- CC-P261-B: in the Turkish calendar 29 October is a holiday. One business day after Thursday
  28 October 2027 is Monday 1 November 2027.
- CC-P261-C: in the Chinese calendar one Saturday is a make-up working day. That Saturday is a
  business day.

Each test opens its own synthetic site "cc-p261.test" with its own records and settings. The
calendar enters the site through the product's HTTP endpoint
`platform_core.api.work_calendar.import_work_calendar`. The site's holiday source is a fake
`HolidaySource` listed in the `work_calendar_holiday_sources` hook. No outside service is called.
The answers then come from the public SDK functions `platform_core.sdk.is_business_day` and
`platform_core.sdk.add_business_days`. Only the Frappe framework boundary is stood in.
"""

import importlib
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
SOURCE_PATH = "fake_holidays.FakeHolidaySource"
PRODUCT_MODULES = (
	"platform_core.sdk",
	"platform_core.sdk.work_calendar",
	"platform_core.api.work_calendar",
	"platform_core.shell.doctype.plt_work_calendar.plt_work_calendar",
)


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _decorator(*_args, **_kwargs):
	return lambda function: function


class StandInValidationError(Exception):
	pass


class StandInPermissionError(Exception):
	pass


class Row(dict):
	"""A child row that reads like a Frappe document."""

	def __getattr__(self, key):
		return self.get(key)


class StandInDocument:
	"""The part of `frappe.model.document.Document` that the work calendar uses."""

	def __init__(self, site, doctype, values=None):
		self._site = site
		self.doctype = doctype
		self.name = None
		self.exceptions = []
		for key, field_value in (values or {}).items():
			setattr(self, key, field_value)

	def get(self, key, default=None):
		return getattr(self, key, default)

	def set(self, key, rows):
		setattr(self, key, rows)

	def append(self, key, row):
		getattr(self, key).append(Row(row))

	def insert(self):
		self._site.store(self, create=True)
		return self

	def save(self):
		self._site.store(self, create=False)
		return self


class Site:
	"""One synthetic site: its Country rows, its work calendars, its user and its settings."""

	def __init__(self, name: str, source):
		self.name = name
		self.countries = {"Türkiye", "China", "Saudi Arabia"}
		self.calendars = {}
		self.user_roles = {"System Manager"}
		self.conf = {"work_calendar_holiday_source": SOURCE_PATH}
		self.hooks = {"work_calendar_holiday_sources": [SOURCE_PATH]}
		self.source = source
		self.controller = None

	def store(self, doc, create: bool):
		doc.validate()
		if "System Manager" not in self.user_roles:
			raise StandInPermissionError(doc.doctype)
		name = f"{doc.country}-{doc.year}"
		if create and name in self.calendars:
			raise StandInValidationError("duplicate")
		doc.name = name
		self.calendars[name] = {
			"country": doc.country,
			"year": doc.year,
			**{day: getattr(doc, day) for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")},
			"exceptions": [Row(row) for row in doc.exceptions],
		}

	def get_value(self, doctype, filters, field):
		if doctype != "PLT Work Calendar":
			return None
		for name, record in self.calendars.items():
			if record["country"] == filters["country"] and record["year"] == filters["year"]:
				return name
		return None

	def exists(self, doctype, name):
		return doctype == "Country" and name in self.countries

	def get_doc(self, doctype, name):
		record = self.calendars[name]
		doc = self.controller(self, doctype, {k: v for k, v in record.items() if k != "exceptions"})
		doc.name = name
		doc.exceptions = [Row(row) for row in record["exceptions"]]
		return doc

	def new_doc(self, doctype):
		return self.controller(self, doctype)

	def frappe(self) -> dict[str, types.ModuleType]:
		def throw(message, exc=StandInValidationError, title=None):
			raise exc(message)

		db = types.SimpleNamespace(get_value=self.get_value, exists=self.exists)
		frappe_mod = _module(
			"frappe",
			whitelist=_decorator,
			_=lambda text, context=None: text,
			throw=throw,
			PermissionError=StandInPermissionError,
			ValidationError=StandInValidationError,
			conf=self.conf,
			db=db,
			get_doc=self.get_doc,
			new_doc=self.new_doc,
			get_hooks=lambda name: self.hooks.get(name, []),
			get_attr=lambda path: self.source if path == SOURCE_PATH else None,
			has_permission=lambda doctype, ptype="read", **_kw: "System Manager" in self.user_roles,
		)
		model = _module("frappe.model")
		document = _module("frappe.model.document", Document=StandInDocument)
		api_pkg = _module("platform_core.api")
		api_pkg.__path__ = [str(PACKAGE / "api")]
		return {
			"frappe": frappe_mod,
			"frappe.model": model,
			"frappe.model.document": document,
			"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
			"platform_core.api": api_pkg,
		}


class FakeHolidaySource:
	"""Synthetic holiday data. It stands in for an app's real source and calls no service."""

	def __init__(self):
		self.requests = []

	def calendar(self, country, year):
		from platform_core.sdk.work_calendar import (
			HOLIDAY,
			WORKING_DAY,
			CalendarException,
			CalendarYear,
			MissingWorkCalendarError,
		)

		self.requests.append((country, year))
		monday_to_friday = frozenset({0, 1, 2, 3, 4})
		calendars = {
			("Türkiye", 2027): (monday_to_friday, (CalendarException(date(2027, 10, 29), HOLIDAY, "Republic Day"),)),
			# Sunday is 6 in `date.weekday()`. Sunday to Thursday is 6, 0, 1, 2 and 3.
			("Saudi Arabia", 2027): (frozenset({6, 0, 1, 2, 3}), ()),
			("China", 2027): (
				monday_to_friday,
				(
					CalendarException(date(2027, 10, 1), HOLIDAY, "National Day"),
					CalendarException(date(2027, 9, 25), WORKING_DAY, "Make-up working day"),
				),
			),
		}
		if (country, year) not in calendars:
			raise MissingWorkCalendarError(country, year)
		weekdays, exceptions = calendars[(country, year)]
		return CalendarYear(country, year, weekdays, exceptions)


class CCP261Sandbox(unittest.TestCase):
	"""Opens the synthetic "cc-p261.test" site and loads the product modules against it."""

	def setUp(self):
		self.source = FakeHolidaySource()
		self.site = Site("cc-p261.test", self.source)
		self.enterContext(patch.dict(sys.modules, self.site.frappe()))
		for name in PRODUCT_MODULES:
			sys.modules.pop(name, None)
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		self.sdk = importlib.import_module("platform_core.sdk")
		self.api = importlib.import_module("platform_core.api.work_calendar")
		controller = importlib.import_module(PRODUCT_MODULES[-1])
		self.site.controller = controller.PLTWorkCalendar

	def import_calendar(self, country, year):
		return self.api.import_work_calendar(country=country, year=str(year))


class WorkWeekTest(CCP261Sandbox):
	def test_friday_is_not_business_day_in_sunday_to_thursday_week(self):
		"""CC-P261-A."""
		self.import_calendar("Saudi Arabia", 2027)
		friday = date(2027, 10, 29)
		self.assertEqual(friday.weekday(), 4)
		self.assertFalse(self.sdk.is_business_day(friday, "Saudi Arabia"))
		self.assertTrue(self.sdk.is_business_day(date(2027, 10, 31), "Saudi Arabia"))
		self.assertEqual(self.sdk.add_business_days(date(2027, 10, 28), 1, "Saudi Arabia"), date(2027, 10, 31))


class HolidayTest(CCP261Sandbox):
	def test_republic_day_is_skipped_when_adding_business_day(self):
		"""CC-P261-B."""
		summary = self.import_calendar("Türkiye", 2027)
		self.assertEqual(summary["name"], "Türkiye-2027")
		self.assertEqual(summary["holidays"], 1)
		self.assertEqual(self.source.requests, [("Türkiye", 2027)])
		self.assertFalse(self.sdk.is_business_day(date(2027, 10, 29), "Türkiye"))
		self.assertEqual(self.sdk.add_business_days(date(2027, 10, 28), 1, "Türkiye"), date(2027, 11, 1))
		self.assertEqual(self.sdk.add_business_days(date(2027, 11, 1), -1, "Türkiye"), date(2027, 10, 28))


class MakeUpWorkingDayTest(CCP261Sandbox):
	def test_make_up_saturday_is_business_day(self):
		"""CC-P261-C."""
		self.import_calendar("China", 2027)
		saturday = date(2027, 9, 25)
		self.assertEqual(saturday.weekday(), 5)
		self.assertTrue(self.sdk.is_business_day(saturday, "China"))
		self.assertFalse(self.sdk.is_business_day(date(2027, 9, 18), "China"))
		self.assertFalse(self.sdk.is_business_day(date(2027, 10, 1), "China"))
		self.assertEqual(self.sdk.add_business_days(date(2027, 9, 24), 1, "China"), saturday)


class ImportRulesTest(CCP261Sandbox):
	def test_second_import_replaces_record(self):
		self.import_calendar("Türkiye", 2027)
		self.import_calendar("Türkiye", 2027)
		self.assertEqual(list(self.site.calendars), ["Türkiye-2027"])
		self.assertEqual(len(self.site.calendars["Türkiye-2027"]["exceptions"]), 1)

	def test_user_without_permission_is_refused(self):
		self.site.user_roles = set()
		with self.assertRaises(StandInPermissionError):
			self.import_calendar("Türkiye", 2027)
		self.assertEqual(self.source.requests, [])
		self.assertEqual(self.site.calendars, {})

	def test_source_not_listed_by_an_app_is_refused(self):
		self.site.hooks = {}
		with self.assertRaises(StandInValidationError):
			self.import_calendar("Türkiye", 2027)
		self.assertEqual(self.source.requests, [])

	def test_unknown_country_and_bad_year_are_refused(self):
		for country, year in (("Atlantis", 2027), ("Türkiye", "next"), ("Türkiye", 1800)):
			with self.subTest(country=country, year=year), self.assertRaises(StandInValidationError):
				self.api.import_work_calendar(country=country, year=year)
		self.assertEqual(self.site.calendars, {})

	def test_missing_year_is_not_guessed(self):
		self.import_calendar("Türkiye", 2027)
		missing = importlib.import_module("platform_core.sdk.work_calendar").MissingWorkCalendarError
		with self.assertRaises(missing):
			self.sdk.add_business_days(date(2027, 12, 31), 1, "Türkiye")
		with self.assertRaises(missing):
			self.sdk.is_business_day(date(2027, 10, 29), "China")

	def test_hand_edited_record_is_checked(self):
		self.import_calendar("Türkiye", 2027)
		doc = self.site.get_doc("PLT Work Calendar", "Türkiye-2027")
		doc.append("exceptions", {"exception_date": "2028-01-01", "exception_type": "Holiday"})
		with self.assertRaises(StandInValidationError):
			doc.save()
		doc = self.site.get_doc("PLT Work Calendar", "Türkiye-2027")
		for day in ("monday", "tuesday", "wednesday", "thursday", "friday"):
			setattr(doc, day, 0)
		with self.assertRaises(StandInValidationError):
			doc.save()


if __name__ == "__main__":
	unittest.main()
