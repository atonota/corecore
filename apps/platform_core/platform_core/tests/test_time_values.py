"""Calendar days and instants are separate types (AJA-1769, AJA-1732, `docs/contracts.md`).

A calendar day never moves with the time zone. A closing instant is stored once, in UTC, and every
reader (API response, notification text) shows that same instant in its own time zone.
The module has no Frappe dependency, so these tests run with plain `unittest`.
"""

import unittest
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from platform_core.time_values import (
	AmbiguousLocalTimeError,
	CalendarDay,
	NonexistentLocalTimeError,
	closing_instant,
	closing_notice,
	closing_payload,
	parse_instant,
)

LONDON = "Europe/London"
ISTANBUL = "Europe/Istanbul"
NEW_YORK = "America/New_York"


class CalendarDayTests(unittest.TestCase):
	def test_calendar_day_does_not_shift_with_time_zone(self):
		day = CalendarDay.parse("2026-03-29")
		for zone in (LONDON, ISTANBUL, NEW_YORK, "Pacific/Kiritimati", "Pacific/Pago_Pago"):
			with self.subTest(zone=zone):
				self.assertEqual(day.in_time_zone(zone).isoformat(), "2026-03-29")
		self.assertEqual(day.to_api(), "2026-03-29")

	def test_calendar_day_rejects_a_value_with_time(self):
		for raw in (
			"2026-03-29T00:00:00",
			"2026-03-29T00:00:00+03:00",
			"29.03.2026",
			"",
			"2026-W13-7",
			"20260329  ",
			"2026-03-29\n",
			"２０２６-03-29",  # noqa: RUF001 - full-width digits are the rejected input
		):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				CalendarDay.parse(raw)

	def test_calendar_day_is_not_a_datetime(self):
		self.assertEqual(CalendarDay.parse("2026-03-29").day, date(2026, 3, 29))
		with self.assertRaises(TypeError):
			CalendarDay(datetime(2026, 3, 29, 12, 0))


class ClosingInstantTests(unittest.TestCase):
	def test_closing_instant_is_stored_in_utc_with_offset(self):
		stored = closing_instant(datetime(2026, 7, 1, 18, 0), ISTANBUL)
		self.assertEqual(stored.utcoffset().total_seconds(), 0)
		self.assertEqual(stored.isoformat(), "2026-07-01T15:00:00+00:00")
		self.assertEqual(
			closing_instant(datetime(2026, 7, 1, 18, 0), LONDON).isoformat(), "2026-07-01T17:00:00+00:00"
		)

	def test_aware_input_keeps_its_instant(self):
		aware = datetime(2026, 7, 1, 18, 0, tzinfo=UTC)
		self.assertEqual(closing_instant(aware, ISTANBUL), aware)

	def test_unknown_time_zone_is_rejected(self):
		with self.assertRaises(ValueError):
			closing_instant(datetime(2026, 7, 1, 18, 0), "Mars/Olympus")

	def test_parse_instant_requires_an_offset(self):
		self.assertEqual(parse_instant("2026-03-29T03:30:00+03:00").isoformat(), "2026-03-29T00:30:00+00:00")
		with self.assertRaises(ValueError):
			parse_instant("2026-03-29T03:30:00")

	def test_parse_instant_accepts_the_contract_form(self):
		self.assertEqual(parse_instant("2026-11-27T06:30:00Z").isoformat(), "2026-11-27T06:30:00+00:00")
		self.assertEqual(
			parse_instant("2026-11-27T09:30:00.123456+03:00").isoformat(), "2026-11-27T06:30:00.123456+00:00"
		)

	def test_parse_instant_rejects_forms_the_contract_rejects(self):
		# `contracts/platform_core-shell.openapi.yaml`, schema `Instant`.
		for raw in (
			"2026-11-27 06:30:00+03:00",
			"20261127T063000+0300",
			"2026-11-27T06:30Z",
			"2026-11-27T06:30:00+0300",
			"2026-11-27T06:30:00z",
			"2026-11-27T06:30:00+03:00\n",
			"２０２６-11-27T06:30:00Z",  # noqa: RUF001 - full-width digits are the rejected input
		):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				parse_instant(raw)

	def test_parse_instant_rejects_offset_minutes_above_59(self):
		for raw in ("2026-11-27T06:30:00+03:99", "2026-11-27T06:30:00+00:60", "2026-11-27T06:30:00-05:75"):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				parse_instant(raw)
		self.assertEqual(parse_instant("2026-11-27T06:30:00+05:45").isoformat(), "2026-11-27T00:45:00+00:00")

	def test_out_of_range_instants_raise_value_error(self):
		for raw in ("0001-01-01T00:00:00+03:00", "9999-12-31T23:59:59-03:00"):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				parse_instant(raw)
		with self.assertRaises(ValueError):
			closing_instant(datetime(1, 1, 1, 0, 0), ISTANBUL)
		with self.assertRaises(ValueError):
			closing_instant(datetime(9999, 12, 31, 23, 0), "America/New_York")
		with self.assertRaises(ValueError):
			closing_payload(datetime(9999, 12, 31, 23, 0, tzinfo=UTC), ISTANBUL)
		with self.assertRaises(ValueError):
			closing_notice(datetime(1, 1, 1, 0, 0, tzinfo=UTC), NEW_YORK)

	def test_closing_instant_takes_only_a_datetime(self):
		for local in (None, "2026-07-01T18:00:00", date(2026, 7, 1)):
			with self.subTest(local=local), self.assertRaises(ValueError):
				closing_instant(local, ISTANBUL)

	def test_local_value_outside_the_contract_form_is_rejected(self):
		# Before 1910 Istanbul used a local mean time offset of +01:56:56. `Instant` has no seconds.
		with self.assertRaises(ValueError):
			closing_payload(datetime(1900, 1, 1, tzinfo=UTC), ISTANBUL)
		payload = closing_payload(datetime(2026, 7, 1, 15, 0, tzinfo=UTC), ISTANBUL)
		self.assertEqual(parse_instant(payload["closes_at_local"]).isoformat(), payload["closes_at"])

	def test_other_tzinfo_classes_are_rejected(self):
		# Only datetime.timezone (fixed offset) and ZoneInfo (wall time) have known rules.
		class NoOffset(tzinfo):
			def utcoffset(self, moment):
				return None

			def dst(self, moment):
				return None

		class LondonLike(tzinfo):
			def utcoffset(self, moment):
				return timedelta(hours=1)

			def dst(self, moment):
				return timedelta(hours=1)

		for zone in (NoOffset(), LondonLike()):
			local = datetime(2026, 10, 25, 1, 30, tzinfo=zone)
			for time_zone in (LONDON, "Asia/Tokyo"):
				with (
					self.subTest(zone=type(zone).__name__, time_zone=time_zone),
					self.assertRaises(ValueError),
				):
					closing_instant(local, time_zone)
		with self.assertRaises(ValueError):
			closing_payload(datetime(2026, 7, 1, 9, 30, tzinfo=NoOffset()), ISTANBUL)

	def test_parse_instant_does_not_drop_digits_silently(self):
		with self.assertRaises(ValueError):
			parse_instant("2026-11-27T06:30:00.123456789+03:00")

	def test_non_text_input_raises_value_error(self):
		for raw in (None, 20261127, b"2026-11-27T06:30:00Z"):
			with self.subTest(raw=raw):
				with self.assertRaises(ValueError):
					parse_instant(raw)
				with self.assertRaises(ValueError):
					CalendarDay.parse(raw)


class DaylightSavingTests(unittest.TestCase):
	def test_api_and_notification_show_the_same_instant_on_transition_night(self):
		# London moves its clocks forward on 29 March 2026 at 01:00 UTC.
		stored = closing_instant(datetime(2026, 3, 29, 2, 30), LONDON)
		self.assertEqual(stored.isoformat(), "2026-03-29T01:30:00+00:00")
		for zone in (LONDON, ISTANBUL):
			with self.subTest(zone=zone):
				payload = closing_payload(stored, zone)
				notice = closing_notice(stored, zone)
				self.assertEqual(payload["closes_at"], "2026-03-29T01:30:00+00:00")
				self.assertEqual(payload["time_zone"], zone)
				self.assertEqual(parse_instant(payload["closes_at_local"]), stored)
				self.assertIn(payload["closes_at_local"], notice)
		self.assertEqual(closing_payload(stored, LONDON)["closes_at_local"], "2026-03-29T02:30:00+01:00")
		self.assertEqual(closing_payload(stored, ISTANBUL)["closes_at_local"], "2026-03-29T04:30:00+03:00")

	def test_repeated_hour_needs_a_choice_and_stores_one_instant(self):
		# London moves its clocks back on 25 October 2026. 01:30 happens twice.
		repeated = datetime(2026, 10, 25, 1, 30)
		with self.assertRaises(AmbiguousLocalTimeError):
			closing_instant(repeated, LONDON)
		first = closing_instant(repeated, LONDON, fold=0)
		second = closing_instant(repeated, LONDON, fold=1)
		self.assertEqual(first.isoformat(), "2026-10-25T00:30:00+00:00")
		self.assertEqual(second.isoformat(), "2026-10-25T01:30:00+00:00")
		self.assertEqual(closing_payload(first, LONDON)["closes_at_local"], "2026-10-25T01:30:00+01:00")
		self.assertEqual(closing_payload(second, LONDON)["closes_at_local"], "2026-10-25T01:30:00+00:00")
		self.assertEqual(parse_instant(closing_payload(first, LONDON)["closes_at_local"]), first)
		self.assertEqual(parse_instant(closing_payload(second, LONDON)["closes_at_local"]), second)

	def test_skipped_hour_is_rejected(self):
		with self.assertRaises(NonexistentLocalTimeError):
			closing_instant(datetime(2026, 3, 29, 1, 30), LONDON)

	def test_invalid_fold_is_rejected(self):
		repeated = datetime(2026, 10, 25, 1, 30)
		for fold in (2, -1, True, False, "1", 1.0):
			for local in (repeated, datetime(2026, 7, 1, 18, 0)):
				with self.subTest(fold=fold, local=local), self.assertRaises(ValueError) as caught:
					closing_instant(local, LONDON, fold=fold)
				self.assertNotIsInstance(caught.exception, AmbiguousLocalTimeError)

	def test_zone_aware_input_is_checked_like_wall_time(self):
		# A ZoneInfo datetime is a wall time. Python would pick its offset from `fold` without a warning.
		london = ZoneInfo(LONDON)
		with self.assertRaises(NonexistentLocalTimeError):
			closing_instant(datetime(2026, 3, 29, 1, 30, tzinfo=london), LONDON)
		repeated = datetime(2026, 10, 25, 1, 30, tzinfo=london)
		with self.assertRaises(AmbiguousLocalTimeError):
			closing_instant(repeated, LONDON)
		self.assertEqual(closing_instant(repeated, LONDON, fold=1).isoformat(), "2026-10-25T01:30:00+00:00")
		self.assertEqual(
			closing_instant(datetime(2026, 7, 1, 18, 0, tzinfo=london), LONDON).isoformat(),
			"2026-07-01T17:00:00+00:00",
		)

	def test_zone_aware_input_from_another_zone_is_rejected(self):
		with self.assertRaises(ValueError):
			closing_instant(datetime(2026, 7, 1, 18, 0, tzinfo=ZoneInfo(ISTANBUL)), LONDON)

	def test_fixed_offset_input_keeps_its_instant(self):
		fixed = datetime(2026, 10, 25, 1, 30, tzinfo=timezone(timedelta(hours=1)))
		self.assertEqual(closing_instant(fixed, LONDON).isoformat(), "2026-10-25T00:30:00+00:00")

	def test_fold_is_ignored_when_the_hour_is_not_repeated(self):
		self.assertEqual(
			closing_instant(datetime(2026, 7, 1, 18, 0), LONDON, fold=1).isoformat(),
			"2026-07-01T17:00:00+00:00",
		)


if __name__ == "__main__":
	unittest.main()
