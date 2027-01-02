# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.capacity` (CC-P687)."""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p443 import FakePermissionError
from platform_core.tests import test_cc_p687 as capacity_trial


class TestCapacityEndpointAccess(unittest.TestCase):
	"""Verify guest denial and foreign company denial for `verify_workstation_capacity`."""

	call_capacity = capacity_trial.TestWorkstationCapacity.call_capacity

	def assert_refused(self, caller: str) -> None:
		site = capacity_trial.CapacityTrialSite()
		site.user = caller
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			self.call_capacity(site)
		self.assertEqual((refusal.exception.http_status_code, site.tables), (403, before))
		self.assertNotIn("Work Order", site.calls)

	def test_verify_workstation_capacity_guest_denied(self):
		self.assert_refused("Guest")

	def test_verify_workstation_capacity_foreign_data_denied(self):
		self.assert_refused(capacity_trial.USER_OTHER_TENANT)


if __name__ == "__main__":
	unittest.main()
