# SPDX-License-Identifier: MIT
"""Employee reporting is optional. Security evidence is independent."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.access.ai_action_log import list_ai_action_logs
from platform_core.ai import access, store

COUNTER = "PLT AI Action Count"


class TestLocationMonitoring(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.rules = {"DE": "anonymized"}
		config = {
			"employee_monitoring": {
				"locations": {"Administrator": "DE"},
				"rules": self.rules,
			}
		}
		self.enterContext(patch.dict(frappe.conf, config))
		# The tests of one class share a transaction. Each test counts from zero.
		frappe.db.delete(COUNTER)

	def record(self):
		with patch.object(frappe.local, "request_ip", "192.0.2.1"):
			return access.record(
				"call", decision="allowed", user="Administrator", principal_type=access.HUMAN
			)

	def test_german_calls_share_one_alias(self):
		self.record()
		first = store.employee_action_report()
		self.record()
		self.assertEqual(len(first), 1)
		self.assertNotIn("Administrator", str(first))
		self.assertNotIn("192.0.2.1", str(first))
		self.assertTrue(first[0]["user"])
		self.assertEqual(store.employee_action_report(), [{"user": first[0]["user"], "calls": 2}])

	def test_off_stops_collection_and_keeps_security_log(self):
		self.rules["DE"] = "off"
		before = frappe.db.count(COUNTER)
		name = self.record()
		self.assertEqual(frappe.db.count(COUNTER), before)
		self.assertEqual(store.employee_action_report(), [])
		log = next(row for row in list_ai_action_logs()["logs"] if row["name"] == name)
		self.assertEqual((log["user"], log["ip"]), ("Administrator", "192.0.2.1"))

	def test_policy_changes_never_reveal_anonymized_history(self):
		self.record()
		self.rules["DE"] = "on"
		self.record()
		self.assertEqual(store.employee_action_report(), [{"user": "Administrator", "calls": 1}])
		self.rules["DE"] = "off"
		self.record()
		self.assertEqual(store.employee_action_report(), [])
		self.rules["DE"] = "anonymized"
		rows = store.employee_action_report()
		self.assertNotIn("Administrator", str(rows))
		self.assertEqual(sum(row["calls"] for row in rows), 1)

	def test_report_requires_system_manager(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				store.employee_action_report()
		finally:
			frappe.set_user("Administrator")

	def test_missing_or_invalid_rule_stops_collection(self):
		before = frappe.db.count(COUNTER)
		self.rules.clear()
		self.record()
		self.rules["DE"] = "invalid"
		self.record()
		self.assertEqual(frappe.db.count(COUNTER), before)

	def test_counter_failure_preserves_the_action_log(self):
		with patch.object(store, "_increment_calls", side_effect=RuntimeError):
			name = self.record()
		self.assertEqual(frappe.db.get_value(store.LOG, name, "ip"), "192.0.2.1")
