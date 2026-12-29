# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `platform_core.api.notification_deliveries` (CC-P433)."""

from __future__ import annotations

import sys
import unittest

from platform_core.tests import test_cc_p433 as delivery_harness


class TestNotificationDeliveryEndpointAccess(unittest.TestCase):
	"""Verify guest denial, member denial and foreign company isolation."""

	def test_list_notification_deliveries_guest_denied(self):
		site = delivery_harness.TrialSite("guest")
		site.send_sms(event="code")
		employee = site.member("member@cc-p433-guest.test", {"Employee"}, ["Trial Company A"])
		for user in ("Guest", employee):
			with self.subTest(user=user), self.assertRaises(sys.modules["frappe"].PermissionError):
				site.ask(user)

	def test_list_notification_deliveries_foreign_data_denied(self):
		site = delivery_harness.TrialSite("foreign")
		site.send_sms(event="code")
		other_admin = site.member("admin.b@cc-p433-foreign.test", {"Tenant Admin"}, ["Trial Company B"])
		self.assertEqual(site.ask(other_admin)["deliveries"], [])


if __name__ == "__main__":
	unittest.main()
