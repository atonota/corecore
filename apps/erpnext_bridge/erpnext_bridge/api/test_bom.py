# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.bom` (CC-P685)."""

from __future__ import annotations

import copy
import unittest

from platform_core.tests import test_cc_p685 as bom_trial

COMPANY_ALPHA = bom_trial.COMPANY_ALPHA


class TestBomEndpointAccess(unittest.TestCase):
	"""Verify guest denial and foreign company denial for `get_bill_of_materials`."""

	call_bom = bom_trial.TestBillOfMaterialsRead.call_bom

	def assert_refused(self, caller: str) -> None:
		"""Call the endpoint as `caller`. It must raise 403, leak no BOM row and mutate no table."""
		site = bom_trial.BomTrialSite()
		site.user = caller
		before = copy.deepcopy(site.tables)
		with self.assertRaises(bom_trial.FakePermissionError) as refusal:
			self.call_bom(site, company=COMPANY_ALPHA, item_code="TABLE", bom="BOM-TABLE-001")
		self.assertEqual((refusal.exception.http_status_code, site.tables), (403, before))
		self.assertNotIn("BOM-TOP-001", str(refusal.exception))

	def test_get_bill_of_materials_guest_denied(self):
		self.assert_refused("Guest")

	def test_get_bill_of_materials_foreign_data_denied(self):
		self.assert_refused(bom_trial.USER_BETA_MANAGER)


if __name__ == "__main__":
	unittest.main()
