"""Check the G-39 fixture shipped with Press TR."""

import io
import json
import logging
import runpy
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
FIXTURE = APP / "fixtures" / "site_config_key.json"
# The customer owns these three values. Press hides them but the customer may write them.
CUSTOMER_PASSWORD_KEYS = {"mail_password", "encryption_key", "backup_encryption_key"}
# AJA-2854: the customer must not write these tenant keys through Press. The list is from AJA-2862.
# The sets are grouped by Press type so that no key name sits next to a string value.
LOCKED_KEYS_BY_TYPE = {
	"Boolean": {
		"identity_keycloak_only",
		"mcp_oauth_enabled",
		"mobile_allow_development_http",
		# CC-P762: identity-sync marks a closing company, also when it has no valid end.
		"platform_company_closing",
		# CC-P762: a suspension from before the closing, or in it, stays after a withdrawal.
		"platform_company_keep_suspended",
	},
	"JSON": {
		"identity_oidc_extra_hosts",
		"identity_service_azp",
		"kimlik_mobil_azp",
		"mcp_oauth_client_ids",
		"mobile_disabled_commands",
		"model_gateway_endpoints",
		"shell_mobile_doctypes",
		"shell_navigation_hosts",
		"shell_restricted_doctypes",
		"shell_restricted_fields",
	},
	"Number": {
		"model_gateway_user_requests_per_minute",
	},
	"Password": {
		"atonota_verification_secret",
		"keycloak_client_secret",
		"keycloak_service_client_secret",
		"kimlik_deletion_hmac_key",
		"mcp_oauth_introspection_secret",
		"mobile_cursor_key",
	},
	"String": {
		"ai_agent_audience",
		"identity_brand_name",
		"identity_console_url",
		"identity_oidc_issuer",
		"keycloak_client_id",
		"keycloak_internal_url",
		"keycloak_organization_id",
		"keycloak_public_url",
		"keycloak_realm",
		"keycloak_service_client_id",
		"mcp_oauth_resource",
		"mobile_identity_sync_url",
		"panel_manifest_path",
		# CC-P762: only identity-sync sets the company status and the end of its withdrawal period.
		"platform_company_status",
		"platform_company_withdraw_until",
		"platform_panel_url",
	},
}
LOCKED_KEY_TYPES = {key: kind for kind, keys in LOCKED_KEYS_BY_TYPE.items() for key in keys}
LOCKED_KEYS = set(LOCKED_KEY_TYPES)
PASSWORD_KEYS = CUSTOMER_PASSWORD_KEYS | {key for key, kind in LOCKED_KEY_TYPES.items() if kind == "Password"}
INTERNAL_KEYS = {"host_name", "server_script_enabled", "plan_limit"} | LOCKED_KEYS


class SiteConfigKeysTest(unittest.TestCase):
	def test_fixture_declares_only_config_metadata(self):
		rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
		self.assertEqual(len(rows), len(PASSWORD_KEYS | INTERNAL_KEYS))
		self.assertEqual({row["key"] for row in rows}, PASSWORD_KEYS | INTERNAL_KEYS)
		for row in rows:
			with self.subTest(key=row["key"]):
				self.assertEqual(set(row), {"doctype", "name", "key", "type", "internal"})
				self.assertEqual(row["doctype"], "Site Config Key")
				self.assertEqual(row["name"], row["key"])

		self.assertEqual({row["key"] for row in rows if row["type"] == "Password"}, PASSWORD_KEYS)
		self.assertEqual({row["key"] for row in rows if row["internal"]}, INTERNAL_KEYS)
		for row in rows:
			if row["key"] in LOCKED_KEYS:
				with self.subTest(key=row["key"]):
					self.assertEqual(row["type"], LOCKED_KEY_TYPES[row["key"]])

	def test_fixture_locks_the_tenant_identity_keys(self):
		rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
		internal = {row["key"]: row["internal"] for row in rows}
		self.assertEqual(len(LOCKED_KEYS), 38)
		for key in sorted(LOCKED_KEYS):
			with self.subTest(key=key):
				self.assertEqual(internal.get(key), 1)
		self.assertFalse(CUSTOMER_PASSWORD_KEYS & INTERNAL_KEYS)

	def test_fixture_export_is_limited_to_the_fixture_keys(self):
		fixtures = runpy.run_path(str(APP / "hooks.py"))["fixtures"]
		rule = next(rule for rule in fixtures if rule["dt"] == "Site Config Key")
		[(field, operator, keys)] = rule["filters"]
		self.assertEqual((field, operator), ("key", "in"))
		self.assertCountEqual(keys, PASSWORD_KEYS | INTERNAL_KEYS)

	@unittest.skipUnless(find_spec("press"), "Requires the Press bench")
	def test_press_masks_configured_passwords_with_the_seed(self):
		import frappe
		from press.press.doctype.site_config.site_config import SiteConfig

		rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
		synthetic_value = "synthetic-g39-value-for-log-test"

		def get_all(doctype, filters=None, fields=None, pluck=None, **kwargs):
			self.assertEqual(doctype, "Site Config Key")
			matches = []
			for row in rows:
				if all(
					row.get(field) in expected[1] if isinstance(expected, list) else row.get(field) == expected
					for field, expected in (filters or {}).items()
				):
					matches.append(row)
			if pluck:
				return [row[pluck] for row in matches]
			return [frappe._dict({field: row.get(field) for field in fields or ["name"]}) for row in matches]

		configs = [
			SimpleNamespace(key=key, value=synthetic_value, type="String") for key in sorted(PASSWORD_KEYS)
		]
		configs.append(SimpleNamespace(key="custom_public", value="visible", type="String"))
		stdout = io.StringIO()
		stderr = io.StringIO()
		log = io.StringIO()
		log_handler = logging.StreamHandler(log)
		root = logging.getLogger()
		level = root.level
		root.addHandler(log_handler)
		root.setLevel(logging.DEBUG)
		try:
			with (
				patch.object(frappe, "get_all", side_effect=get_all),
				patch.object(frappe, "db", SimpleNamespace(get_all=get_all)),
				redirect_stdout(stdout),
				redirect_stderr(stderr),
			):
				listed_configs = SiteConfig.format_config_for_list(configs)
		finally:
			root.removeHandler(log_handler)
			root.setLevel(level)

		values = {config.key: config.value for config in listed_configs}
		for key in PASSWORD_KEYS:
			with self.subTest(key=key):
				self.assertEqual(values[key], "*******")
		self.assertEqual(values["custom_public"], "visible")
		emitted = json.dumps([vars(config) for config in listed_configs])
		for text in (emitted, stdout.getvalue(), stderr.getvalue(), log.getvalue()):
			self.assertNotIn(synthetic_value, text)

	@unittest.skipUnless(find_spec("press"), "Requires the Press bench")
	def test_press_panel_lists_only_public_fixture_keys(self):
		from press.api import site

		rows = json.loads(FIXTURE.read_text(encoding="utf-8"))

		def get_all(doctype, filters, fields, *, order_by):
			self.assertEqual(doctype, "Site Config Key")
			self.assertIn("key", fields)
			return [
				{field: row.get(field) for field in fields}
				for row in rows
				if all(row.get(field) == expected for field, expected in filters.items())
			]

		with patch.object(site.frappe, "get_all", side_effect=get_all):
			standard_keys = site.get_site_config_standard_keys()

		listed = {row["key"] for row in standard_keys}
		self.assertEqual(listed, CUSTOMER_PASSWORD_KEYS)
		self.assertFalse(listed & LOCKED_KEYS)

	@unittest.skipUnless(find_spec("press"), "Requires the Press bench")
	def test_press_update_config_skips_locked_keys(self):
		import inspect

		import frappe
		from press.api import site
		from press.utils import get_client_blacklisted_keys

		rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
		types = {row["key"]: row["type"] for row in rows}

		def get_all(doctype, fields=None, filters=None, **kwargs):
			# Press's own blacklist is left empty. The fixture alone must lock the keys.
			if doctype == "Site Config Key Blacklist":
				return []
			self.assertEqual(doctype, "Site Config Key")
			return [
				frappe._dict(key=row["key"])
				for row in rows
				if all(bool(row.get(field)) == bool(expected) for field, expected in (filters or {}).items())
			]

		written = []
		stored_site = SimpleNamespace(configuration=[], update_site_config=written.extend)
		database = SimpleNamespace(
			exists=lambda doctype, key: key in types,
			get_value=lambda doctype, key, field: types[key],
		)
		requested = [{"key": key, "value": "customer-value", "type": "String"} for key in sorted(LOCKED_KEYS)]
		requested.append({"key": "custom_public", "value": "visible", "type": "String"})
		# The decorators check the team and the session. This test checks only the key filter.
		update_config = inspect.unwrap(site.update_config)

		# Press keeps the blacklist for five minutes. Clear it before and after the call.
		get_client_blacklisted_keys.clear_cache()
		try:
			with (
				patch.object(frappe, "get_all", side_effect=get_all),
				patch.object(frappe, "db", database),
				patch.object(frappe, "get_doc", return_value=stored_site) as get_doc,
			):
				update_config("tenant.example.test", json.dumps(requested))
		finally:
			get_client_blacklisted_keys.clear_cache()

		get_doc.assert_called_once_with("Site", "tenant.example.test")
		written_keys = {row.key for row in written}
		for key in sorted(LOCKED_KEYS):
			with self.subTest(key=key):
				self.assertNotIn(key, written_keys)
		self.assertEqual({row.key: row.value for row in written}, {"custom_public": "visible"})
