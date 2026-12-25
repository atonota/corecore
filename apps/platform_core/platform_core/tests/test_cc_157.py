# SPDX-License-Identifier: MIT
"""A stored instant is shown in the user's time zone (CC-157).

The tests call the shell module's public API, as other platform_core modules do.
Each case sets its own user time zone and restores it, so one example cannot affect the other.
"""

from datetime import UTC, datetime

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.shell.api import show_instant

STORED = "2027-01-01T22:30:00Z"


class UserZoneCase(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.user = frappe.session.user
		previous = frappe.db.get_value("User", self.user, "time_zone")
		self.addCleanup(frappe.db.set_value, "User", self.user, "time_zone", previous)

	def use_zone(self, zone):
		frappe.db.set_value("User", self.user, "time_zone", zone)


class IstanbulDisplayTest(UserZoneCase):
	def test_cc_157_a_utc_evening_shows_next_day_in_istanbul(self):
		self.use_zone("Europe/Istanbul")

		shown = show_instant(STORED, self.user)

		self.assertEqual(shown["at"], "2027-01-01T22:30:00+00:00")
		self.assertEqual(shown["time_zone"], "Europe/Istanbul")
		self.assertEqual(shown["at_local"], "2027-01-02T01:30:00+03:00")

	def test_aware_datetime_gives_the_same_result(self):
		self.use_zone("Europe/Istanbul")

		shown = show_instant(datetime(2027, 1, 1, 22, 30, tzinfo=UTC), self.user)

		self.assertEqual(shown["at_local"], "2027-01-02T01:30:00+03:00")


class ZoneChangeTest(UserZoneCase):
	def test_cc_157_b_moving_to_another_zone_keeps_the_stored_instant(self):
		self.use_zone("Europe/Istanbul")
		before = show_instant(STORED, self.user)

		self.use_zone("America/New_York")
		after = show_instant(STORED, self.user)

		self.assertEqual(before["at"], "2027-01-01T22:30:00+00:00")
		self.assertEqual(after["at"], before["at"])
		self.assertEqual(after["time_zone"], "America/New_York")
		self.assertEqual(after["at_local"], "2027-01-01T17:30:00-05:00")
		self.assertNotEqual(after["at_local"], before["at_local"])

	def test_text_without_offset_is_rejected(self):
		self.use_zone("Europe/Istanbul")

		with self.assertRaises(ValueError):
			show_instant("2027-01-01T22:30:00", self.user)
