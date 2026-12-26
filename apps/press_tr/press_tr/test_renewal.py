# SPDX-License-Identifier: AGPL-3.0
"""Exercise the Press endpoints and the daily billing entry point without a live site."""

import importlib.util
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo


class PressSubscription:
	def create_usage_record(self, date=None):
		self.invoices.append(date)
		self.charges.append(date)

	def save(self, **kwargs):
		self.saved = self.nonrenewal_period_end


class RenewalTest(unittest.TestCase):
	def setUp(self):
		self.now = datetime(2026, 12, 31, 23, 59, tzinfo=ZoneInfo("Europe/Istanbul"))
		self.invoice = SimpleNamespace(period_end=self.now.date())
		self.team = SimpleNamespace(name="company", get_upcoming_invoice=Mock(return_value=self.invoice))
		self.marketplace = Mock()
		self.marketplace.get_subscription_info.side_effect = lambda: {"enabled": self.doc.enabled}
		frappe = SimpleNamespace(
			whitelist=lambda **kwargs: lambda fn: fn,
			utils=SimpleNamespace(getdate=lambda day=None: day or self.now.date()),
			get_doc=lambda *args, **kwargs: self.doc,
			PermissionError=PermissionError,
			form_dict={},
			session=SimpleNamespace(user="owner"),
		)
		modules = {
			"frappe": frappe,
			"frappe.rate_limiter": SimpleNamespace(rate_limit=frappe.whitelist),
			"press_tr.press_identity.customer": SimpleNamespace(team_admin=lambda fields: self.team),
			"press_tr": SimpleNamespace(entitlement=SimpleNamespace(current=lambda team: None)),
			"press.api.developer.marketplace": SimpleNamespace(
				DeveloperApiHandler=lambda key: self.marketplace
			),
		}
		self.enterContext(patch.dict(sys.modules, modules))
		spec = importlib.util.spec_from_file_location(
			"renewal_under_test", Path(__file__).with_name("renewal.py")
		)
		renewal = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(renewal)

		self.api = renewal

		class Subscription(renewal.SubscriptionPeriod, PressSubscription):
			pass

		self.doc = Subscription()
		self.doc.enabled = 1
		self.doc.document_type = "Marketplace App"
		self.doc.team = self.team.name
		self.doc.nonrenewal_period_end = None
		self.doc.charges = []
		self.doc.invoices = []
		self.marketplace.app_subscription_doc = self.doc

	def test_stop_keeps_paid_access_until_next_midnight(self):
		self.api.stop_renewal("sub")
		self.assertEqual(self.doc.saved, self.now.date())
		plan_status = self.api.get_subscription_info("key")
		self.assertEqual(plan_status["enabled"], 1)
		self.assertEqual(plan_status["access_ends_at"], self.now.timestamp() + 60)
		self.now += timedelta(minutes=1)
		self.assertEqual(self.api.get_subscription_info("key")["enabled"], 0)

	def test_no_new_charge_or_period_after_cancellation(self):
		self.doc.create_usage_record(self.now.date())
		self.api.stop_renewal("sub")
		before = (self.doc.charges.copy(), self.doc.invoices.copy())
		self.now += timedelta(minutes=1)
		self.api.stop_renewal("sub")
		self.team.get_upcoming_invoice.assert_called_once()
		self.doc.create_usage_record()
		self.doc.create_usage_record()
		self.assertEqual((self.doc.charges, self.doc.invoices), before)
		self.assertFalse(self.doc.enabled)

	def test_stop_renewal_foreign_data_denied(self):
		self.doc.team = "other"
		with self.assertRaises(PermissionError):
			self.api.stop_renewal("sub")
		self.assertIsNone(self.doc.nonrenewal_period_end)

	def test_stop_renewal_guest_denied(self):
		self.api.frappe.session.user = "Guest"
		with self.assertRaises(PermissionError):
			self.api.stop_renewal("sub")
		self.assertIsNone(self.doc.nonrenewal_period_end)

	def test_get_subscription_info_guest_denied(self):
		with self.assertRaises(PermissionError):
			self.api.get_subscription_info("")
		self.marketplace.get_subscription_info.assert_not_called()

	def test_get_subscription_info_foreign_data_denied(self):
		self.api.frappe.form_dict = {"site": "another.example.test"}
		with self.assertRaises(PermissionError):
			self.api.get_subscription_info("key")
		self.marketplace.get_subscription_info.assert_not_called()
