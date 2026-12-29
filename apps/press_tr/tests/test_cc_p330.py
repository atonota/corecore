# SPDX-License-Identifier: AGPL-3.0
"""CC-P330: support response time and service credit by language and region.

The tests call the product entry points ``press_tr.api.support_sla.response_time`` and
``press_tr.api.support_sla.service_credit``. A fake ``frappe`` holds the Press site configuration
with made-up contracts, the caller's roles and the Team read permission.

Acceptance criteria:
- CC-P330-A: The window is 09:00 to 18:00. A German ticket opens on Friday at 17:00 and is answered
  on Monday at 09:30. Expected: the response time is 90 minutes.
- CC-P330-B: The outage credit exceeds the cap. Expected: the credit equals the cap.
- CC-P330-C: The time is counted in a week with a daylight saving change. Expected: the time is
  right by the local wall clock.
"""

import importlib
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[1]

CONTRACTS = {
	"team-a": {
		"languages": {
			"en": {"timezone": "Europe/London", "hours": "always"},
			"de": {"timezone": "Europe/Berlin", "days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"},
		},
		"credit": {
			"currency": "TRY",
			"monthly_fee": "10000.00",
			"cap": "2500.00",
			"tiers": [
				{"min_outage_minutes": 30, "percent": "10"},
				{"min_outage_minutes": 240, "percent": "50"},
			],
		},
	},
}


class FrappeError(Exception):
	pass


class FakeTeam:
	def __init__(self, test, name):
		self.test = test
		self.name = name

	def check_permission(self, ptype):
		self.test.permission_checks.append((self.name, ptype))
		if self.name not in self.test.readable_teams:
			raise self.test.frappe.PermissionError("Team")


class SupportSlaEndpointTest(unittest.TestCase):
	def setUp(self):
		frappe = ModuleType("frappe")
		frappe._ = lambda text, context=None: text
		frappe.PermissionError = type("PermissionError", (FrappeError,), {})
		frappe.ValidationError = type("ValidationError", (FrappeError,), {})
		frappe.DoesNotExistError = type("DoesNotExistError", (FrappeError,), {})
		frappe.whitelist = lambda **_kwargs: lambda function: function
		frappe.session = SimpleNamespace(user="operator@example.test")
		frappe.conf = {"ptr_support_contracts": CONTRACTS}
		self.roles = {"System Manager"}
		self.readable_teams = {"team-a", "team-b"}
		self.permission_checks = []

		def throw(message, exc=FrappeError):
			raise exc(message)

		def only_for(role):
			if role not in self.roles:
				raise frappe.PermissionError(role)

		frappe.throw = throw
		frappe.only_for = only_for
		frappe.get_doc = lambda doctype, name: FakeTeam(self, name) if doctype == "Team" else None
		api = ModuleType("press_tr.api")
		api.__path__ = [str(APP_ROOT / "press_tr/api")]
		for patcher in (
			patch.object(sys, "path", [str(APP_ROOT), *sys.path]),
			patch.dict(sys.modules, {"frappe": frappe, "press_tr.api": api}),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		for name in ("press_tr.api.support_sla", "press_tr.support.sla"):
			sys.modules.pop(name, None)
		self.frappe = frappe
		self.api = importlib.import_module("press_tr.api.support_sla")

	def response_time(self, *args, team="team-a"):
		return self.api.response_time(team, *args)

	def service_credit(self, minutes, team="team-a"):
		return self.api.service_credit(team, minutes)

	def test_cc_p330_a_german_ticket_counts_only_window_minutes(self):
		# Friday 4 December 2026, 17:00 to Monday 7 December 2026, 09:30 in Berlin.
		german = self.response_time("de", "2026-12-04T17:00:00+01:00", "2026-12-07T09:30:00+01:00")
		self.assertEqual(german, {"language": "de", "response_minutes": 90})
		# English is open every hour, so the same ticket counts the whole weekend.
		english = self.response_time("en", "2026-12-04T16:00:00+00:00", "2026-12-07T08:30:00+00:00")
		self.assertEqual(english["response_minutes"], (2 * 24 + 16) * 60 + 30)

	def test_cc_p330_b_credit_never_exceeds_contract_cap(self):
		# 50 % of 10000.00 is 5000.00, above the 2500.00 cap.
		capped = self.service_credit(300)
		self.assertEqual(Decimal(capped["credit"]), Decimal("2500.00"))
		self.assertEqual(capped["cap"], "2500.00")
		self.assertTrue(capped["capped"])
		below = self.service_credit(45)
		self.assertEqual(below["credit"], "1000.00")
		self.assertFalse(below["capped"])
		self.assertEqual(self.service_credit(10)["credit"], "0.00")

	def test_cc_p330_c_daylight_saving_week_uses_local_wall_clock(self):
		# Berlin moves to summer time on Sunday 29 March 2026. The Monday window opens at 09:00 CEST.
		spring = self.response_time("de", "2026-03-27T17:00:00+01:00", "2026-03-30T09:30:00+02:00")
		self.assertEqual(spring["response_minutes"], 90)
		# The same instants written in UTC give the same answer.
		utc = self.response_time("de", "2026-03-27T16:00:00+00:00", "2026-03-30T07:30:00+00:00")
		self.assertEqual(utc["response_minutes"], 90)
		# Berlin returns to winter time on Sunday 25 October 2026. Monday opens at 09:00 CET (08:00 UTC).
		autumn = self.response_time("de", "2026-10-23T17:00:00+02:00", "2026-10-26T08:30:00+00:00")
		self.assertEqual(autumn["response_minutes"], 90)

	def test_only_a_system_manager_calculates(self):
		self.roles = {"Press Support Agent"}
		with self.assertRaises(self.frappe.PermissionError):
			self.service_credit(300)
		self.assertEqual(self.permission_checks, [])

	def test_team_read_permission_is_checked(self):
		self.readable_teams = set()
		with self.assertRaises(self.frappe.PermissionError):
			self.response_time("de", "2026-12-04T17:00:00+01:00", "2026-12-07T09:30:00+01:00")
		self.assertEqual(self.permission_checks, [("team-a", "read")])

	def test_team_without_contract_is_not_found(self):
		with self.assertRaises(self.frappe.DoesNotExistError):
			self.response_time("de", "2026-12-04T17:00:00+01:00", "2026-12-07T09:30:00+01:00", team="team-b")

	def test_invalid_requests_are_validation_errors(self):
		for call in (
			lambda: self.response_time("fr", "2026-12-04T17:00:00+01:00", "2026-12-07T09:30:00+01:00"),
			lambda: self.response_time("de", "2026-12-04T17:00:00", "2026-12-07T09:30:00+01:00"),
			lambda: self.response_time("de", "2026-12-07T09:30:00+01:00", "2026-12-04T17:00:00+01:00"),
			lambda: self.service_credit(-1),
			lambda: self.service_credit(1.5),
		):
			with self.assertRaises(self.frappe.ValidationError):
				call()


if __name__ == "__main__":
	unittest.main()
