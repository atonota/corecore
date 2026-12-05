"""G-4 panel defaults and repeatable application without a running site."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2] / "apps" / "press_tr" / "press_tr"
REGISTRY_CREDENTIAL_FIELD = "docker_registry_password"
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
		self.frappe = Mock(
			spec=["get_single", "whitelist", "only_for", "conf", "has_permission", "throw", "PermissionError", "_"]
		)
		self.frappe._.side_effect = lambda message, **options: message
		self.frappe.whitelist.side_effect = lambda **options: lambda method: method
		self.frappe.conf = {}
		self.frappe.PermissionError = PermissionError
		self.frappe.throw.side_effect = PermissionError
		self.frappe.has_permission.return_value = True
		self.frappe.get_single.return_value = self.doc

	def load_applicator(self):
		spec = importlib.util.spec_from_file_location("panel_settings", APP / "panel_settings.py")
		module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, frappe=self.frappe):
			spec.loader.exec_module(module)
		return module

	def test_second_run_makes_no_changes(self):
		apply = self.load_applicator().apply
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

	def test_invalid_private_values_are_rejected_before_loading_settings(self):
		apply = self.load_applicator().apply
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder) / "settings.json"
			for invalid_config in (
				{"trial_sites_count": 2},
				{"bench_configuration": "{}"},
				{REGISTRY_CREDENTIAL_FIELD: ""},
				{REGISTRY_CREDENTIAL_FIELD: "********"},
				[],
			):
				with self.subTest(config=invalid_config):
					path.write_text(json.dumps(invalid_config), encoding="utf-8")
					with self.assertRaises(ValueError):
						apply(path)
		self.frappe.get_single.assert_not_called()

	def test_password_mask_does_not_cause_a_second_save(self):
		field = REGISTRY_CREDENTIAL_FIELD
		fixture_value = "test-only-value"
		stored_passwords = {}
		self.doc.get_password.side_effect = lambda field, **options: stored_passwords.get(field)

		def store_password(field, setting_value):
			if field == "docker_registry_password":
				stored_passwords[field] = setting_value
				setting_value = "********"
			self.values[field] = setting_value

		self.doc.set.side_effect = store_password
		apply = self.load_applicator().apply
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder) / "settings.json"
			path.write_text(json.dumps({field: fixture_value}), encoding="utf-8")
			self.assertTrue(apply(path))
			self.assertEqual(self.values[field], "********")
			self.assertFalse(apply(path))
		self.doc.get_password.assert_called_with(field, raise_exception=False)
		self.doc.save.assert_called_once_with()

	def test_http_rejects_unauthorized_users_before_applying_settings(self):
		endpoint = self.load_applicator().apply_panel_settings
		self.frappe.only_for.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			endpoint()
		self.frappe.only_for.assert_called_once_with("System Manager")
		self.frappe.get_single.assert_not_called()

	def test_http_uses_only_server_configured_private_file(self):
		endpoint = self.load_applicator().apply_panel_settings
		self.frappe.whitelist.assert_called_once_with(methods=["POST"])
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder) / "settings.json"
			path.write_text('{"cluster": "test-cluster"}', encoding="utf-8")
			self.frappe.conf["panel_settings_path"] = str(path)
			with self.assertRaises(TypeError):
				endpoint(private_settings_path=str(path))
			self.assertEqual(endpoint(), {"changed": True})
			self.assertEqual(endpoint(), {"changed": False})
		self.assertEqual(self.values["cluster"], "test-cluster")
		self.doc.save.assert_called_once_with()

	def test_http_requires_write_permission_for_panel_settings(self):
		endpoint = self.load_applicator().apply_panel_settings
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			endpoint()
		self.frappe.has_permission.assert_called_once_with("Press Settings", "write")
		self.frappe._.assert_called_once_with(
			"You do not have permission to write panel settings.", context="press_tr"
		)
		self.frappe.get_single.assert_not_called()
