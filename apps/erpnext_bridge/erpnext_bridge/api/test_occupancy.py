# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.occupancy` (CC-P443)."""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p443 import (
	COMPANY_ALPHA,
	USER_BETA_MANAGER,
	FakePermissionError,
	OccupancyTrialCase,
	OccupancyTrialSite,
)


class TestOccupancyEndpointAccess(OccupancyTrialCase):
	"""Verify guest denial and foreign company denial for `verify_team_occupancy`."""

	def assert_refused(self, caller: str) -> None:
		site = OccupancyTrialSite(with_hrms=True)
		site.user = caller
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			self.call_occupancy(site, company=COMPANY_ALPHA, from_date="2027-10-25", to_date="2027-10-31")
		self.assertEqual((refusal.exception.http_status_code, site.tables), (403, before))

	def test_verify_team_occupancy_guest_denied(self):
		self.assert_refused("Guest")

	def test_verify_team_occupancy_foreign_data_denied(self):
		self.assert_refused(USER_BETA_MANAGER)


del OccupancyTrialCase

if __name__ == "__main__":
	unittest.main()
