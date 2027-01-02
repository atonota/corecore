# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.journal` (CC-P679).

The trial site keeps two companies. A guest and the accountant of the other company post nothing.
"""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p679 import (
	ACCOUNTANT_A,
	ACCOUNTANT_B,
	FakePermissionError,
	JournalTrialCase,
	JournalTrialSite,
)


class TestJournalEndpointAccess(JournalTrialCase):
	"""Verify guest denial and foreign company denial of both journal endpoints."""

	def assert_refused(self, caller: str, action: str, *, submitted: bool = False) -> None:
		site = JournalTrialSite()
		if submitted:
			self.call_bridge(site, "submit_journal_entry", name="ACC-JV-A-1")
		site.user = caller
		before = (copy.deepcopy(site.gl), site.entries["ACC-JV-A-1"].docstatus)
		with self.assertRaises(FakePermissionError) as refusal:
			self.call_bridge(site, action, name="ACC-JV-A-1")
		after = (site.gl, site.entries["ACC-JV-A-1"].docstatus)
		self.assertEqual((refusal.exception.http_status_code, after), (403, before))

	def test_submit_journal_entry_guest_denied(self):
		self.assert_refused("Guest", "submit_journal_entry")

	def test_submit_journal_entry_foreign_data_denied(self):
		self.assert_refused(ACCOUNTANT_B, "submit_journal_entry")

	def test_cancel_journal_entry_guest_denied(self):
		self.assert_refused("Guest", "cancel_journal_entry", submitted=True)

	def test_cancel_journal_entry_foreign_data_denied(self):
		self.assert_refused(ACCOUNTANT_B, "cancel_journal_entry", submitted=True)

	def test_cancel_journal_entry_allowed_accountant_reverses(self):
		site = JournalTrialSite()
		self.call_bridge(site, "submit_journal_entry", name="ACC-JV-A-1")
		site.user = ACCOUNTANT_A
		self.assertEqual(self.call_bridge(site, "cancel_journal_entry", name="ACC-JV-A-1")["docstatus"], 2)


del JournalTrialCase

if __name__ == "__main__":
	unittest.main()
