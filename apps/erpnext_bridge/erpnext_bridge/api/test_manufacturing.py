# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.manufacturing` (CC-P686).

A guest and a user of the other company complete nothing and move no stock.
"""

from __future__ import annotations

import copy

from platform_core.tests.test_cc_p383 import OTHER_COMPANY_BUYER, FakePermissionError, PurchasingTrialCase, fresh_key
from platform_core.tests.test_cc_p686 import WORK_ORDER, ManufacturingTrialSite


class TestManufacturingEndpointAccess(PurchasingTrialCase):
	"""Verify guest denial and foreign company denial of the work order completion endpoint."""

	def refuse_completion(self, user: str) -> None:
		site = ManufacturingTrialSite()
		site.user = user
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError):
			self.call_bridge(site, "complete_work_order", work_order=WORK_ORDER, qty="4", operation_key=fresh_key())
		self.assertEqual((site.tables, site.ledger), (before, []))

	def test_complete_work_order_guest_denied(self):
		self.refuse_completion("Guest")

	def test_complete_work_order_foreign_data_denied(self):
		self.refuse_completion(OTHER_COMPANY_BUYER)


# The shared base class holds no test. Hide it, so a test loader does not list it here.
del PurchasingTrialCase


if __name__ == "__main__":
	import unittest

	unittest.main()
