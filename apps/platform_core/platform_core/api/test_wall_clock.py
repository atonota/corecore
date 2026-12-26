# SPDX-License-Identifier: MIT
"""Refusals of the wall-time recalculation endpoint (CC-P260).

The endpoint reads every future event of the site and can rewrite their UTC instants. Only the
System Manager may call it. A guest and a tenant user without that role are refused before any
event is read, so they see no event data and nothing is written. The cases reuse the cc-p260 trial
site of `platform_core.tests.test_cc_p260`. Only the Frappe framework boundary is stood in.
"""

import unittest
from contextlib import ExitStack

from platform_core.tests.test_cc_p260 import CHANGED_TZDB, _istanbul_and_london_site, wall_clock_api


class TestRecalculateWallClockEventsRefusals(unittest.TestCase):
	def call(self, sandbox, apply):
		read = []
		original = sandbox.db.get_all
		sandbox.frappe.get_all = lambda *args, **kwargs: read.append(args) or original(*args, **kwargs)
		with ExitStack() as stack:
			sandbox._framework(stack, CHANGED_TZDB)
			with self.assertRaises(PermissionError):
				wall_clock_api.recalculate_wall_clock_events(apply=apply)
		return read

	def test_recalculate_wall_clock_events_guest_denied(self):
		sandbox = _istanbul_and_london_site("cc-p260-guest.test", "Guest", roles=("Guest",))
		before = {name: dict(row) for name, row in sandbox.db.events.items()}
		for apply in (0, 1):
			with self.subTest(apply=apply):
				self.assertEqual(self.call(sandbox, apply), [])
		self.assertEqual(sandbox.db.writes, [])
		self.assertEqual(sandbox.db.events, before)

	def test_recalculate_wall_clock_events_foreign_data_denied(self):
		# A tenant user may read their own records, but not the site's whole event list.
		sandbox = _istanbul_and_london_site(
			"cc-p260-foreign.test", "member@cc-p260-foreign.test", roles=("Website User", "Employee")
		)
		before = {name: dict(row) for name, row in sandbox.db.events.items()}
		for apply in (0, 1):
			with self.subTest(apply=apply):
				self.assertEqual(self.call(sandbox, apply), [])
		self.assertEqual(sandbox.db.writes, [])
		self.assertEqual(sandbox.db.locks, [])
		self.assertEqual(sandbox.db.events, before)


if __name__ == "__main__":
	unittest.main()
