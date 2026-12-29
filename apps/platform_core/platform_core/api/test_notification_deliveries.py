# SPDX-License-Identifier: MIT
"""Authorization tests of the notification delivery endpoint (CC-P433), on the trial site of test_cc_p433.

A guest and a member without the administrator role are refused. Another company's admin sees no record.
"""

import sys
import unittest

from platform_core.tests import test_cc_p433 as cc


class NotificationDeliveryEndpointAccessTest(unittest.TestCase):
	def test_list_notification_deliveries_guest_denied(self):
		site = cc.TrialSite("guest")
		site.send_sms(event="code")
		member = site.member("member@cc-p433-guest.test", {"Employee"}, ["Trial Company A"])
		for caller in ("Guest", member):
			with self.assertRaises(sys.modules["frappe"].PermissionError):
				site.ask(caller)

	def test_list_notification_deliveries_foreign_data_denied(self):
		site = cc.TrialSite("foreign")
		site.send_sms(event="code")
		other_admin = site.member("admin.b@cc-p433-foreign.test", {"Tenant Admin"}, ["Trial Company B"])
		self.assertEqual(site.ask(other_admin)["deliveries"], [])
