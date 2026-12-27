# SPDX-License-Identifier: AGPL-3.0
"""CW-P47: the panel band reads the service announcements that operations sent."""

import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

from iyzico_stubs import load_file
from panel_read_stubs import CustomerSession, PanelSite, load_endpoint
from test_cc_p202 import CUSTOMER_USER, FakePermissionError

ServiceAnnouncementAccessTests = load_file(
	"press_tr/api/test_announcements.py"
).ServiceAnnouncementAccessTests
DOCTYPE = "PTR Status Announcement"
# The site clock of the stubs: 27 December 2026 12:00 in Europe/Istanbul.
NOW_UTC = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)


def outage(service="Panel", started_at=NOW_UTC - timedelta(hours=1)):
	return SimpleNamespace(kind="outage", service=service, started_at=started_at)


def recovery(service="Panel", resolved_at=NOW_UTC):
	return SimpleNamespace(kind="recovery", service=service, resolved_at=resolved_at)


def maintenance(starts_at, ends_at, service="Panel"):
	return SimpleNamespace(kind="maintenance", service=service, starts_at=starts_at, ends_at=ends_at)


class ServiceAnnouncementCase(ServiceAnnouncementAccessTests, unittest.TestCase):
	def setUp(self):
		self.site = PanelSite()
		self.site.doctype_permissions[DOCTYPE] = {
			"System Manager": {"read", "create", "delete"},
			"Press User": {"read"},
		}
		self.customer = CustomerSession(self.site)
		self.form = self.customer.form
		self.framework, self.api = load_endpoint(
			self, self.site, "press_tr.api.announcements", customer=self.customer
		)
		self.store = self.api.service_announcements
		self.site.user = CUSTOMER_USER

	def sign_out(self):
		self.customer.signed_in = False

	def announce(self, announcement, key):
		self.site.user = "Administrator"
		try:
			return self.store.record(announcement, key)
		finally:
			self.site.user = CUSTOMER_USER

	def list_shown(self):
		return self.api.list_service_announcements()

	def shown(self):
		return [(row["kind"], row["service"]) for row in self.list_shown()["announcements"]]

	def test_an_outage_has_no_end_and_times_are_in_utc(self):
		self.announce(outage(), "outage-1")
		listed = self.list_shown()
		self.assertEqual(len(listed["announcements"]), 1)
		row = listed["announcements"][0]
		self.assertEqual((row["kind"], row["service"]), ("outage", "Panel"))
		self.assertEqual(row["starts_at"], "2026-12-27T08:00:00Z")
		self.assertIsNone(row["ends_at"])
		self.assertIsNone(listed["status_page_url"])
		self.assertEqual(
			self.customer.limits,
			[("press_tr.api.announcements.list_service_announcements", 120, 3600)],
		)

	def test_the_same_event_is_stored_once(self):
		self.assertTrue(self.announce(outage(), "outage-1"))
		self.assertFalse(self.announce(outage(), "outage-1"))
		self.assertEqual(len(self.site.records[DOCTYPE]), 1)

	def test_a_recovery_closes_the_outage_of_the_same_service_only(self):
		self.announce(outage(), "outage-1")
		self.announce(outage("Email"), "outage-2")
		self.announce(recovery(resolved_at=NOW_UTC - timedelta(minutes=5)), "recovery-1")
		self.assertEqual(self.shown(), [("outage", "Email"), ("recovery", "Panel")])

	def test_a_recovery_that_was_stored_first_still_closes_its_outage(self):
		self.announce(recovery(resolved_at=NOW_UTC - timedelta(minutes=5)), "recovery-1")
		self.announce(outage(), "outage-1")
		self.announce(outage("Email"), "outage-2")
		self.announce(outage(started_at=NOW_UTC - timedelta(minutes=1)), "outage-3")
		self.assertEqual(self.shown(), [("outage", "Panel"), ("outage", "Email"), ("recovery", "Panel")])

	def test_planned_maintenance_never_pushes_a_running_event_out(self):
		hour = timedelta(hours=1)
		self.announce(outage(started_at=NOW_UTC - 72 * hour), "outage-1")
		self.announce(maintenance(NOW_UTC - hour, NOW_UTC + hour, "Email"), "running")
		for day in range(25, 0, -1):
			start = NOW_UTC + 24 * day * hour
			self.announce(maintenance(start, start + hour, f"Day {day}"), f"day-{day}")
		shown = self.shown()
		self.assertEqual(len(shown), 20)
		self.assertEqual(
			shown[:4],
			[
				("outage", "Panel"),
				("maintenance", "Email"),
				("maintenance", "Day 1"),
				("maintenance", "Day 2"),
			],
		)

	def test_a_resent_recovery_closes_an_outage_that_is_still_open(self):
		self.announce(recovery(resolved_at=NOW_UTC - timedelta(minutes=5)), "recovery-1")
		self.announce(outage(), "outage-1")
		# The two notices can be stored at the same moment, so neither sees the other.
		for row in self.site.records[DOCTYPE].values():
			if row["kind"] == "outage":
				row["shown_until"] = None
		self.assertIn(("outage", "Panel"), self.shown())
		self.assertFalse(self.announce(recovery(resolved_at=NOW_UTC - timedelta(minutes=5)), "recovery-1"))
		self.assertEqual(self.shown(), [("recovery", "Panel")])

	def test_an_old_recovery_leaves_the_band(self):
		self.announce(recovery(resolved_at=NOW_UTC - timedelta(hours=24)), "recovery-1")
		self.assertEqual(self.shown(), [])

	def test_upcoming_and_running_maintenance_is_shown_until_its_end(self):
		hour = timedelta(hours=1)
		self.announce(maintenance(NOW_UTC + 24 * hour, NOW_UTC + 26 * hour), "upcoming")
		self.announce(maintenance(NOW_UTC - hour, NOW_UTC + hour, "Email"), "running")
		self.announce(maintenance(NOW_UTC - 2 * hour, NOW_UTC, "Backup"), "finished")
		self.assertEqual(self.shown(), [("maintenance", "Email"), ("maintenance", "Panel")])
		self.assertEqual(self.list_shown()["announcements"][1]["ends_at"], "2026-12-28T11:00:00Z")

	def test_only_a_plain_https_status_page_is_returned(self):
		self.site.conf["press_status_page_url"] = "https://status.example.test/tr"
		self.assertEqual(self.list_shown()["status_page_url"], "https://status.example.test/tr")
		for address in (
			"http://status.example.test",
			"javascript:alert(1)",
			"https://user:pass@status.example.test",
			"https://status.example.test/\n",
			"https://[broken",
			"",
			5,
		):
			with self.subTest(address=address):
				self.site.conf["press_status_page_url"] = address
				self.assertIsNone(self.list_shown()["status_page_url"])

	def test_a_missing_document_permission_refuses_the_list(self):
		self.site.doctype_permissions[DOCTYPE] = {}
		with self.assertRaises(FakePermissionError):
			self.list_shown()


if __name__ == "__main__":
	unittest.main()
