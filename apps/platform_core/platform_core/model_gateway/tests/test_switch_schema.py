# SPDX-License-Identifier: MIT
import json
import unittest
from pathlib import Path


class TestSettingsSchema(unittest.TestCase):
	def test_site_has_one_default_off_disable_flag(self):
		schema = Path(__file__).resolve().parents[1] / "doctype/plt_ai_settings/plt_ai_settings.json"
		settings = json.loads(schema.read_text())
		self.assertEqual(settings["name"], "PLT AI Settings")
		self.assertEqual(settings["module"], "Model Gateway")
		self.assertEqual(settings["issingle"], 1)
		(flag,) = settings["fields"]
		self.assertEqual(
			(flag["fieldname"], flag["fieldtype"], str(flag["default"])), ("disable_ai", "Check", "0")
		)
		self.assertEqual(
			settings["permissions"], [{"role": "System Manager", "read": 1, "write": 1, "create": 1}]
		)
