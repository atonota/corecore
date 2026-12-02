"""G-36 checks for the offline operations monitoring template."""

import json
import unittest
from pathlib import Path


SETTINGS = Path(__file__).resolve().parents[1] / "operations-monitoring.example.json"


class OperationsMonitoringTest(unittest.TestCase):
	def setUp(self):
		self.config = json.loads(SETTINGS.read_text(encoding="utf-8"))

	def test_incident_detection_is_enabled_with_separate_thresholds(self):
		settings = self.config["incident_settings"]
		self.assertIs(settings["enable_incident_detection"], True)
		thresholds = settings["confirmation_threshold_seconds"]
		self.assertEqual(set(thresholds), {"day", "night"})
		for duration_seconds in thresholds.values():
			self.assertIs(type(duration_seconds), int)
			self.assertGreater(duration_seconds, 0)
		self.assertNotEqual(thresholds["day"], thresholds["night"])

	def test_both_channels_have_placeholder_recipients(self):
		recipients = self.config["incident_settings"]["recipients"]
		for channel, placeholder in (("telegram", "<TELEGRAM_CHAT_ID>"), ("email", "alerts@example.invalid")):
			with self.subTest(channel=channel):
				self.assertTrue(recipients[channel])
				self.assertEqual(set(recipients[channel]), {placeholder})

	def test_agent_update_requires_rc_before_other_environments(self):
		policy = self.config["agent_update"]
		self.assertEqual(policy["doctype"], "Agent Update")
		self.assertEqual(policy["stages"][0], {"environment": "rc", "requires_success_in": []})
		self.assertGreater(len(policy["stages"]), 1)
		environments = set()
		for stage in policy["stages"][1:]:
			environment = stage["environment"]
			self.assertIn(environment, {"alpha", "beta", "prod"})
			self.assertNotIn(environment, environments)
			self.assertIn("rc", stage["requires_success_in"])
			environments.add(environment)
		self.assertIn("prod", environments)

	def test_observability_records_use_placeholder_endpoints(self):
		servers = self.config["servers"]
		self.assertEqual(set(servers), {"trace", "analytics"})
		for kind, doctype in (("trace", "Trace Server"), ("analytics", "Analytics Server")):
			with self.subTest(kind=kind):
				self.assertEqual(servers[kind]["doctype"], doctype)
				self.assertEqual(servers[kind]["endpoint"], f"https://{kind}.example.invalid")
