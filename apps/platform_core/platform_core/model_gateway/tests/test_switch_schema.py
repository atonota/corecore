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
		fields = {field["fieldname"]: field for field in settings["fields"]}
		flag = fields["disable_ai"]
		self.assertEqual(
			(flag["fieldname"], flag["fieldtype"], str(flag["default"])), ("disable_ai", "Check", "0")
		)
		self.assertEqual([name for name in fields if fields[name]["fieldtype"] == "Check"], ["disable_ai"])
		self.assertEqual(
			settings["permissions"], [{"role": "System Manager", "read": 1, "write": 1, "create": 1}]
		)

	def test_required_connection_is_one_api_and_one_model(self):
		# CC-153: the site's own connection is chosen as an API and a model.
		schema = Path(__file__).resolve().parents[1] / "doctype/plt_ai_settings/plt_ai_settings.json"
		fields = {field["fieldname"]: field for field in json.loads(schema.read_text())["fields"]}
		self.assertEqual(
			(fields["required_api"]["fieldtype"], fields["required_api"]["options"]), ("Link", "PLT AI API")
		)
		self.assertEqual(
			(fields["required_model"]["fieldtype"], fields["required_model"]["options"]),
			("Link", "PLT AI Model"),
		)
		self.assertEqual(fields["required_model"]["mandatory_depends_on"], "required_api")
		self.assertTrue(all(field.get("description") for field in fields.values()))
