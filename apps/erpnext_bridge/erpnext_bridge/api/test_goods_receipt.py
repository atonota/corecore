# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.goods_receipt` (CC-P691)."""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p691 import (
	BETA_CLERK,
	TENANT_ALPHA,
	WAREHOUSE_ALPHA,
	FakePermissionError,
	Log02TrialCase,
	Log02TrialSite,
	fresh_key,
)


class TestGoodsReceiptEndpointAccess(Log02TrialCase):
	"""Verify guest denial and foreign company denial for `record_partial_purchase_receipt`."""

	def assert_refused(self, caller: str) -> None:
		site = Log02TrialSite(TENANT_ALPHA)
		site.user = caller
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			self.call_receipt(
				site,
				purchase_order="PUR-ORD-2027-00001",
				warehouse=WAREHOUSE_ALPHA,
				items=[{"item_code": "PART-100", "qty": "2"}],
				operation_key=fresh_key(),
			)
		self.assertEqual((refusal.exception.http_status_code, site.tables), (403, before))

	def test_record_partial_purchase_receipt_guest_denied(self):
		self.assert_refused("Guest")

	def test_record_partial_purchase_receipt_foreign_data_denied(self):
		self.assert_refused(BETA_CLERK)


del Log02TrialCase

if __name__ == "__main__":
	unittest.main()
