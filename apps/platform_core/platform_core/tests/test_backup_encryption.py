# SPDX-License-Identifier: MIT
"""G-49: every site encrypts its backups with a key that the backup tool accepts.

Expected values come from G-49 in the decision site (`src/data/requirements.json`).
The tests write the backup key of the test site and put the former state back afterwards.
The test runs on a separate test site through `dev/bin/test`.
"""

import base64
import json
from unittest import mock

import frappe
from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache
from frappe.installer import update_site_config
from frappe.tests import IntegrationTestCase

from platform_core.config import backup_encryption, desk_policy

KEY_NAME = "backup_encryption_key"
SETTINGS_STEP = "platform_core.config.desk_policy.apply"
DASH_FIRST = "-" + "A" * 42 + "="
OPERATOR_WORDS = "words an operator chose"


def stored_config():
	with open(frappe.get_site_path("site_config.json"), encoding="utf-8") as stream:
		return json.load(stream)


def is_frappe_key(text):
	return len(text) == 44 and len(base64.urlsafe_b64decode(text)) == 32


class TestBackupEncryption(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		former = stored_config().get(KEY_NAME)
		self.addCleanup(self.hold, former)

	def hold(self, held, setting=None):
		"""Leave the site with `held` as its backup key; None removes the key."""
		if held is None:
			with open(frappe.get_site_path("site_config.json"), encoding="utf-8") as stream:
				config = json.load(stream)
			config.pop(KEY_NAME, None)
			with open(frappe.get_site_path("site_config.json"), "w", encoding="utf-8") as stream:
				json.dump(config, stream, indent=1)
			frappe.conf.pop(KEY_NAME, None)
		else:
			update_site_config(KEY_NAME, held)
			frappe.conf[KEY_NAME] = held
		if setting is not None:
			frappe.db.set_single_value("System Settings", "encrypt_backup", setting)
			clear_system_settings_cache()
			# The next reading comes from the cache, as it does when a backup follows a migration.
			self.assertEqual(self.setting(), setting)

	def setting(self):
		"""The value a backup reads."""
		return frappe.get_system_settings("encrypt_backup")

	def test_registered_settings_step_runs_it_on_install_and_after_migration(self):
		for event in ("after_install", "after_migrate"):
			with self.subTest(event=event):
				self.assertEqual(frappe.get_hooks(event).count(SETTINGS_STEP), 1)
		with mock.patch.object(backup_encryption, "apply") as step:
			desk_policy.apply()
		step.assert_called_once_with()

	def test_site_without_a_key_gets_one_and_the_setting_is_on(self):
		for held in (None, ""):
			with self.subTest(held=held):
				self.hold(held, setting=0)
				backup_encryption.apply()
				written = stored_config()[KEY_NAME]
				self.assertTrue(is_frappe_key(written))
				self.assertFalse(written.startswith("-"))
				self.assertEqual(frappe.conf[KEY_NAME], written)
				self.assertEqual(self.setting(), 1)

	def test_key_that_begins_with_a_dash_is_replaced(self):
		self.hold(DASH_FIRST, setting=0)
		backup_encryption.apply()
		written = stored_config()[KEY_NAME]
		self.assertNotEqual(written, DASH_FIRST)
		self.assertTrue(is_frappe_key(written))
		self.assertFalse(written.startswith("-"))
		self.assertEqual(self.setting(), 1)

	def test_key_that_may_have_encrypted_a_backup_stays(self):
		for held in (base64.urlsafe_b64encode(b"k" * 32).decode(), OPERATOR_WORDS):
			with self.subTest(held=held[:5]):
				self.hold(held, setting=0)
				backup_encryption.apply()
				self.assertEqual(stored_config()[KEY_NAME], held)
				self.assertEqual(self.setting(), 1)

	def test_new_key_never_begins_with_a_dash(self):
		# The first six bits of these bytes are 111110, the sign "-" in URL-safe base64.
		dash_bytes = b"\xf8" + bytes(31)
		with mock.patch.object(backup_encryption.os, "urandom", side_effect=[dash_bytes, dash_bytes, b"n" * 32]):
			self.assertEqual(backup_encryption.new_key(), base64.urlsafe_b64encode(b"n" * 32).decode())

	def test_key_is_in_place_before_the_setting_is_turned_on(self):
		self.hold(None, setting=0)
		seen = []
		write = frappe.db.set_single_value

		def record(*arguments, **options):
			seen.append(stored_config().get(KEY_NAME))
			return write(*arguments, **options)

		with mock.patch.object(frappe.db, "set_single_value", side_effect=record):
			backup_encryption.apply()
		self.assertEqual(seen, [stored_config()[KEY_NAME]])

	def test_second_run_changes_nothing(self):
		self.hold(None, setting=0)
		backup_encryption.apply()
		written = stored_config()
		modified = frappe.db.get_single_value("System Settings", "modified")
		with mock.patch.object(backup_encryption, "update_site_config") as write:
			backup_encryption.apply()
		write.assert_not_called()
		self.assertEqual(stored_config(), written)
		self.assertEqual(frappe.db.get_single_value("System Settings", "modified"), modified)

	def test_setting_that_is_on_is_not_written_again(self):
		self.hold(OPERATOR_WORDS, setting=1)
		with mock.patch.object(frappe.db, "set_single_value") as write:
			backup_encryption.apply()
		write.assert_not_called()
