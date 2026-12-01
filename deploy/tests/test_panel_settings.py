"""G-4 panel defaults and repeatable application without a running site."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2] / "apps" / "press_tr" / "press_tr"
FIXED = {
	"realtime_job_updates": 1,
	"enable_google_oauth": 0,
	"enable_email_pre_verification": 0,
	"disallow_disposable_emails": 1,
	"trial_sites_count": 1,
}
PLACEHOLDERS = {
	"domain",
	"cluster",
	"docker_registry_url",
	"docker_registry_namespace",
	"docker_registry_username",
	"docker_registry_password",
	"build_server",
	"monitor_server",
	"log_server",
	"certbot_directory",
	"eff_registration_email",
	"rsa_key_size",
	"enable_site_pooling",
	"tls_renewal_queue_size",
	"telegram_alerts_chat_group",
	"email_recipients",
}


class PanelSettingsTest(unittest.TestCase):
	def test_template_contains_only_approved_constants_and_empty_placeholders(self):
		config = json.loads((APP / "panel_settings.json").read_text(encoding="utf-8"))
		self.assertEqual(config, FIXED | dict.fromkeys(PLACEHOLDERS))
		for field, expected in FIXED.items():
			self.assertIs(type(config[field]), type(expected))

	def setUp(self):
		self.doc = Mock()
		self.values = {"domain": "existing.invalid", "bench_configuration": "{}"}
		self.doc.get.side_effect = self.values.get
		self.doc.set.side_effect = self.values.__setitem__
		self.frappe = Mock(spec=["get_single"])
		self.frappe.get_single.return_value = self.doc

	def load_applicator(self):
		spec = importlib.util.spec_from_file_location("panel_settings", APP / "panel_settings.py")
		module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, frappe=self.frappe):
			spec.loader.exec_module(module)
		return module.apply

	def test_second_run_makes_no_changes(self):
		apply = self.load_applicator()
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder) / "settings.json"
			path.write_text('{"cluster": "test-cluster", "enable_site_pooling": 0}', encoding="utf-8")
			self.assertTrue(apply(path))
			self.doc.save.assert_called_once_with()
			self.doc.set.reset_mock()
			self.doc.save.reset_mock()
			self.assertFalse(apply(path))
		self.doc.set.assert_not_called()
		self.doc.save.assert_not_called()
		self.assertEqual(
			self.values,
			FIXED | {
				"domain": "existing.invalid",
				"bench_configuration": "{}",
				"cluster": "test-cluster",
				"enable_site_pooling": 0,
			},
		)

	def test_private_values_cannot_override_fixed_or_unmanaged_fields(self):
		apply = self.load_applicator()
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder) / "settings.json"
			for invalid_config in ({"trial_sites_count": 2}, {"bench_configuration": "{}"}, []):
				with self.subTest(config=invalid_config):
					path.write_text(json.dumps(invalid_config), encoding="utf-8")
					with self.assertRaises(ValueError):
						apply(path)
		self.frappe.get_single.assert_not_called()
