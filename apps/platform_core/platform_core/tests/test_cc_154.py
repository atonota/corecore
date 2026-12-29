# SPDX-License-Identifier: MIT
"""Site retention through the model gateway's public purge interface."""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from platform_core.model_gateway import api, maintenance, policy


class UsageRetentionTest(unittest.TestCase):
	def setUp(self):
		self.now = datetime(2026, 12, 1)
		self.rows = {}
		self.site = self.enterContext(patch.object(maintenance, "frappe"))
		self.site.conf = {"model_gateway_usage_retention_days": 400}
		self.site.ValidationError = frappe.ValidationError
		self.site.QueryDeadlockError = frappe.QueryDeadlockError
		self.site.get_roles.return_value = ["System Manager"]
		self.site.qb.get_query.side_effect = self.query
		self.site.delete_doc.side_effect = self.delete
		self.enterContext(patch.object(maintenance, "_", lambda text, context=None: text))
		self.enterContext(patch.object(policy, "require_user"))
		self.enterContext(patch.object(maintenance, "now_datetime", return_value=self.now))

	def query(self, doctype, *, filters, **kwargs):
		self.assertEqual(doctype, "PLT AI Usage Log")
		operator, cutoff = filters["attempted_at"]
		self.assertEqual(operator, "<")
		self.assertEqual(filters["result"][0], "not in")
		names = filters.get("name", ["in", self.rows])[1]
		query = MagicMock()
		query.run.return_value = [
			SimpleNamespace(name=name, modified=self.now)
			for name, (attempted, usage_status) in self.rows.items()
			if name in names and attempted < cutoff and usage_status not in filters["result"][1]
		]
		return query

	def delete(self, doctype, name, **kwargs):
		self.assertEqual(doctype, "PLT AI Usage Log")
		del self.rows[name]

	def test_cc_154_a_only_before_site_cutoff_is_deleted(self):
		cutoff = self.now - timedelta(days=400)
		self.rows["old"] = (cutoff - timedelta(seconds=1), "success")
		self.rows["boundary"] = (cutoff, "success")
		self.rows["newer"] = (cutoff + timedelta(days=1), "success")
		preview = api.purge_usage_logs(dry_run=True)
		self.assertEqual(preview["names"], ["old"])
		self.assertEqual(api.purge_usage_logs(names=preview["names"])["deleted"], 1)
		self.assertEqual(set(self.rows), {"boundary", "newer"})

	def test_cc_154_b_protected_audit_record_survives_confirmation(self):
		self.rows["audit"] = (self.now - timedelta(days=500), "pending")
		self.assertEqual(api.purge_usage_logs(dry_run=True)["names"], [])
		with self.assertRaises(frappe.ValidationError):
			api.purge_usage_logs(names=["audit"])
		self.assertIn("audit", self.rows)

	def test_longer_retention_blocks_previously_approved_deletion(self):
		self.rows["old"] = (self.now - timedelta(days=401), "success")
		preview = api.purge_usage_logs(dry_run=True)
		self.site.conf["model_gateway_usage_retention_days"] = 500
		with self.assertRaises(frappe.ValidationError):
			api.purge_usage_logs(names=preview["names"])
		self.assertIn("old", self.rows)

	def test_invalid_period_stops_before_query(self):
		for days in (True, 364, 36_501, 400.5, "invalid", None):
			with self.subTest(days=days), self.assertRaises(frappe.ValidationError):
				self.site.conf["model_gateway_usage_retention_days"] = days
				api.purge_usage_logs(dry_run=True)
		self.site.qb.get_query.assert_not_called()
