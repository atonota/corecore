# SPDX-License-Identifier: MIT
"""Site-local subscription renewal through the trusted event and the feature gate."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from platform_core import test_subscription


class RenewalTest(unittest.TestCase):
	def setUp(self):
		self.site = test_subscription.SubscriptionTest()
		self.site.setUp()
		self.gate = self.site.gate
		self.site.frappe.only_for = Mock()
		settings = self.site.config["platform_subscriptions"]["example"]
		settings.pop("trial_ends_at")
		settings["period_ends_at"] = 1000
		self.site.response.update(period_id="cc-169", period_start=1000, period_end=2000)
		self.rows = {}
		self.site.frappe.db = SimpleNamespace(get_value=self.lookup)
		self.site.frappe.get_doc = Mock(side_effect=self.document)

	def lookup(self, doctype, filters, field, **kwargs):
		if isinstance(filters, str):
			return self.rows.get(filters, {}).get(field)
		return max(
			(
				row[field]
				for row in self.rows.values()
				if row["subscription_key"] == filters["subscription_key"]
			),
			default=None,
		)

	def document(self, values):
		return SimpleNamespace(db_insert=lambda **kwargs: self.rows.setdefault(values["name"], values))

	def can_write(self):
		return self.gate.has_feature("example", "export_report")

	def test_cc_169_a_verified_period_extends_access_until_provider_end(self):
		self.assertFalse(self.can_write())
		self.gate.renew_subscription("example", "cc-169")
		self.assertTrue(self.can_write())
		self.site.clock = 2000
		self.assertFalse(self.can_write())

	def test_cc_169_b_repeated_renewal_does_not_add_a_second_period(self):
		self.gate.renew_subscription("example", "cc-169")
		self.gate.subscription_update_hook()
		self.gate.renew_subscription("example", "cc-169")
		self.site.frappe.get_doc.assert_called_once()
		self.site.clock = 2000
		self.assertFalse(self.can_write())

	def test_unverified_or_discontinuous_period_is_rejected(self):
		for changes in ({"period_id": "other"}, {"site": "other"}, {"period_start": 999}, {"enabled": 0}):
			with self.subTest(changes=changes):
				original = self.site.response
				self.site.response = {**original, **changes}
				self.gate.renew_subscription("example", "cc-169")
				self.site.response = original
				self.assertFalse(self.rows)

	def test_reused_id_cannot_confirm_another_interval(self):
		self.gate.renew_subscription("example", "cc-169")
		self.site.response.update(period_start=2000, period_end=3000)
		self.gate.renew_subscription("example", "cc-169")
		self.site.clock = 2000
		self.assertFalse(self.can_write())
		self.site.response.update(period_id="next")
		self.gate.renew_subscription("example", "next")
		self.assertTrue(self.can_write())

	def test_unauthorized_caller_cannot_contact_provider(self):
		self.site.frappe.only_for.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.gate.renew_subscription("example", "cc-169")
		self.site.frappe.only_for.assert_called_once_with("System Manager")
		self.site.post.assert_not_called()
		self.assertFalse(self.rows)
