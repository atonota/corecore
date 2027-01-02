# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.fulfillment` (CC-P699)."""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p699 import FakePermissionError, alpha_site

FOREIGN_USER = "clerk@beta.example.test"
CALLS = {
	"get_sales_order_fulfillment": {"sales_order": "SO-A-0001"},
	"record_shipment_tracking": {"shipment": "SHIP-A-0001", "tracking_status": "Delivered"},
}


class TestFulfillmentEndpointAccess(unittest.TestCase):
	"""Verify guest denial and foreign tenant denial for both fulfillment endpoints."""

	def assert_refused(self, action: str, caller: str) -> None:
		site = alpha_site()
		site.user = caller
		before = copy.deepcopy((site.orders, site.shipments))
		with self.assertRaises(FakePermissionError) as refusal:
			site.call(action, **CALLS[action])
		self.assertEqual((refusal.exception.http_status_code, (site.orders, site.shipments)), (403, before))

	def test_get_sales_order_fulfillment_guest_denied(self):
		self.assert_refused("get_sales_order_fulfillment", "Guest")

	def test_get_sales_order_fulfillment_foreign_data_denied(self):
		self.assert_refused("get_sales_order_fulfillment", FOREIGN_USER)

	def test_record_shipment_tracking_guest_denied(self):
		self.assert_refused("record_shipment_tracking", "Guest")

	def test_record_shipment_tracking_foreign_data_denied(self):
		self.assert_refused("record_shipment_tracking", FOREIGN_USER)


if __name__ == "__main__":
	unittest.main()
