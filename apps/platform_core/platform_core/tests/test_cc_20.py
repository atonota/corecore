# SPDX-License-Identifier: MIT
from unittest import TestCase

from platform_core import test_subscription


class PeriodEndTest(TestCase):
	def test_cached_paid_access_ends_at_midnight(self):
		site = test_subscription.SubscriptionTest()
		site.setUp()
		site.config["platform_subscriptions"]["example"].pop("trial_ends_at")
		end = site.clock + 60
		site.response["access_ends_at"] = end
		site.clock = end - 1
		self.assertTrue(site.gate.has_feature("example", "export_report"))
		site.clock = end
		self.assertFalse(site.gate.has_feature("example", "export_report"))
		site.clock += 1
		self.assertFalse(site.gate.plan_state("example")["state"]["subscribed"])
		site.post.assert_called_once()
