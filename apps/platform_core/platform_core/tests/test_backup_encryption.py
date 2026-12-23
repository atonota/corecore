# SPDX-License-Identifier: MIT
"""G-49: every site encrypts its backups with a key that the backup tool accepts.

Expected values come from G-49 in the decision site (`src/data/requirements.json`).
The tests write the backup key of the test site and put the former state back afterwards.
The test runs on a separate test site through `dev/bin/test`.

Frappe's test runner prints the local variables of a failed test. So no test variable holds a key
of the site or its configuration: the helpers below read them and hand back digests and yes or no.
"""

import base64
import hashlib
import json
import os
import shutil
import tempfile
from unittest import mock

import frappe
from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache
from frappe.installer import update_site_config
from frappe.tests import IntegrationTestCase

from platform_core.config import backup_encryption, desk_policy

KEY_NAME = "backup_encryption_key"
SETTINGS_STEP = "platform_core.config.desk_policy.apply"
ASIDE = ".g49-test"
# Keys the tests choose themselves. None of them is a key of the site.
DASH_FIRST = "-" + "A" * 42 + "="
PLAIN_FIRST = base64.urlsafe_b64encode(b"k" * 32).decode()
# 32 bytes whose text holds both signs of URL-safe base64, "-" and "_", after the first character.
SIGNS_INSIDE = base64.urlsafe_b64encode(b"kkk" + b"\xfb\xef\xbe" * 4 + b"\xff" * 15 + b"kk").decode()
# Keys in another form than the one the backup tool writes. The step must refuse each one.
OTHER_FORMS = (
	"words an operator chose",
	"words\0more words",
	"too-short",
	PLAIN_FIRST + "A",
	PLAIN_FIRST[:20] + ";" + PLAIN_FIRST[21:],
	PLAIN_FIRST[:20] + ";" + PLAIN_FIRST[20:],
	PLAIN_FIRST[:20] + " " + PLAIN_FIRST[20:],
	PLAIN_FIRST[:-1],
	12345,
	-5,
	["a", "list"],
)
USABLE_NEW_KEY = {"frappe_form": True, "dash_first": False, "same_in_this_process": True}


def config_path():
	return frappe.get_site_path("site_config.json")


def digest(text):
	return hashlib.sha256(str(text).encode()).hexdigest()


def config_digest():
	with open(config_path(), "rb") as stream:
		return hashlib.sha256(stream.read()).hexdigest()


def stored_key():
	with open(config_path(), encoding="utf-8") as stream:
		return json.load(stream).get(KEY_NAME)


def key_digest():
	return digest(stored_key())


def key_facts():
	"""What the tests ask about the stored key, as yes or no."""
	key = stored_key() or ""
	try:
		frappe_form = len(key) == 44 and len(base64.urlsafe_b64decode(key)) == 32
	except ValueError:
		frappe_form = False
	return {
		"frappe_form": frappe_form,
		"dash_first": key.startswith("-"),
		"same_in_this_process": frappe.conf.get(KEY_NAME) == key,
	}


def remove_stored_key():
	with open(config_path(), encoding="utf-8") as stream:
		config = json.load(stream)
	config.pop(KEY_NAME, None)
	with open(config_path(), "w", encoding="utf-8") as stream:
		json.dump(config, stream, indent=1)
	frappe.conf.pop(KEY_NAME, None)


def keep_config_aside():
	"""Copy the site configuration next to itself; a copy that is already there is never replaced."""
	aside = config_path() + ASIDE
	try:
		copy = os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	except FileExistsError:
		raise RuntimeError(
			f"{aside} is the site configuration an interrupted run kept. This run changed nothing. "
			f"Compare it with site_config.json, put the right one in place and remove {aside}."
		) from None
	with open(config_path(), "rb") as source, os.fdopen(copy, "wb") as stream:
		stream.write(source.read())
	shutil.copystat(config_path(), aside)


def put_config_back():
	os.replace(config_path() + ASIDE, config_path())


def process_key_keeper():
	"""Return the function that puts the key of this process back.

	`frappe.conf` can hold a key that the common file supplies, so the site's own file cannot
	bring it back. The key stays inside the returned function and reaches no test variable.
	"""
	had_key, former = KEY_NAME in frappe.conf, frappe.conf.get(KEY_NAME)

	def put_back():
		if had_key:
			frappe.conf[KEY_NAME] = former
		else:
			frappe.conf.pop(KEY_NAME, None)

	return put_back


class TestBackupEncryption(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		put_process_key_back = process_key_keeper()
		keep_config_aside()
		self.addCleanup(put_process_key_back)
		self.addCleanup(put_config_back)

	def hold(self, held, setting):
		"""Leave the site with the test key `held` and the setting `setting`; None removes the key."""
		if held is None:
			remove_stored_key()
		else:
			update_site_config(KEY_NAME, held)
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
		# The backup tool takes an empty or false value for a missing key.
		for held in (None, "", False, 0):
			with self.subTest(held=held):
				self.hold(held, setting=0)
				backup_encryption.apply()
				self.assertEqual(key_facts(), USABLE_NEW_KEY)
				self.assertEqual(self.setting(), 1)

	def test_key_that_begins_with_a_dash_requires_operator_recovery(self):
		self.hold(DASH_FIRST, setting=0)
		with self.assertRaises(frappe.ValidationError):
			backup_encryption.apply()
		self.assertEqual(key_digest(), digest(DASH_FIRST))
		self.assertEqual(self.setting(), 0)

	def test_key_that_may_have_encrypted_a_backup_stays(self):
		for held in (PLAIN_FIRST, SIGNS_INSIDE):
			with self.subTest(held=held[:5]):
				self.hold(held, setting=0)
				backup_encryption.apply()
				self.assertEqual(key_digest(), digest(held))
				self.assertEqual(self.setting(), 1)

	def test_new_key_never_begins_with_a_dash(self):
		# The first six bits of these bytes are 111110, the sign "-" in URL-safe base64.
		dash_bytes = b"\xf8" + bytes(31)
		third = digest(base64.urlsafe_b64encode(b"n" * 32).decode())
		random_bytes = [dash_bytes, dash_bytes, b"n" * 32]
		with mock.patch.object(backup_encryption.os, "urandom", side_effect=random_bytes):
			self.assertEqual(digest(backup_encryption.new_key()), third)

	def test_key_is_in_place_before_the_setting_is_turned_on(self):
		self.hold(None, setting=0)
		key_was_usable = []
		write = frappe.db.set_single_value

		def record(*arguments, **options):
			key_was_usable.append(key_facts() == USABLE_NEW_KEY)
			return write(*arguments, **options)

		with mock.patch.object(frappe.db, "set_single_value", side_effect=record):
			backup_encryption.apply()
		self.assertEqual(key_was_usable, [True])

	def test_second_run_changes_nothing(self):
		self.hold(None, setting=0)
		backup_encryption.apply()
		first_run = config_digest()
		modified = frappe.db.get_single_value("System Settings", "modified")
		with mock.patch.object(backup_encryption, "update_site_config") as write:
			backup_encryption.apply()
		# `assert_not_called` would print the key that was written.
		self.assertFalse(write.called, "the second run wrote the key again")
		self.assertEqual(config_digest(), first_run)
		self.assertEqual(frappe.db.get_single_value("System Settings", "modified"), modified)

	def test_key_that_only_the_common_file_supplies_stops_the_step(self):
		self.hold(None, setting=0)
		# `frappe.conf` holds a key and the site's own file holds none, as with a key in the common file.
		with mock.patch.dict(frappe.conf, {KEY_NAME: PLAIN_FIRST}):
			with self.assertRaises(frappe.ValidationError) as stopped:
				backup_encryption.apply()
		self.assertEqual(str(stopped.exception), backup_encryption.SHARED_KEY)
		self.assertTrue(stored_key() is None, "the step wrote a key into the site's own file")
		self.assertEqual(self.setting(), 0)

	def test_key_in_another_form_stops_the_step_and_stays(self):
		for case, held in enumerate(OTHER_FORMS):
			with self.subTest(case=case):
				self.hold(None, setting=0)
				update_site_config(KEY_NAME, held)
				with self.assertRaises(frappe.ValidationError) as stopped:
					backup_encryption.apply()
				self.assertEqual(str(stopped.exception), backup_encryption.UNUSABLE_KEY)
				self.assertTrue(stored_key() == held, "the step changed the key it refused")
				self.assertEqual(self.setting(), 0)

	def test_key_of_this_process_comes_back_when_the_common_file_supplied_it(self):
		# A second keeper stands for `setUp` on a site whose key comes from the common file.
		with mock.patch.dict(frappe.conf, {KEY_NAME: PLAIN_FIRST}):
			put_back = process_key_keeper()
			frappe.conf.pop(KEY_NAME)
			put_back()
			self.assertTrue(frappe.conf.get(KEY_NAME) == PLAIN_FIRST, "the key of this process is gone")
		with mock.patch.dict(frappe.conf):
			frappe.conf.pop(KEY_NAME, None)
			put_back = process_key_keeper()
			frappe.conf[KEY_NAME] = PLAIN_FIRST
			put_back()
			self.assertNotIn(KEY_NAME, frappe.conf)

	def test_copy_an_interrupted_run_kept_is_never_replaced(self):
		# A file in a temporary folder stands for the site configuration: a mistake in the helper
		# must not cost the test site its key.
		with tempfile.TemporaryDirectory() as folder:
			stand_in = os.path.join(folder, "site_config.json")
			with mock.patch(f"{__name__}.config_path", return_value=stand_in):
				with open(stand_in, "w", encoding="utf-8") as stream:
					stream.write("before the interrupted run")
				keep_config_aside()
				with open(stand_in, "w", encoding="utf-8") as stream:
					stream.write("what the interrupted run left")
				with self.assertRaises(RuntimeError):
					keep_config_aside()
				with open(stand_in + ASIDE, encoding="utf-8") as stream:
					self.assertEqual(stream.read(), "before the interrupted run")

	def test_setting_that_is_on_is_not_written_again(self):
		self.hold(PLAIN_FIRST, setting=1)
		with mock.patch.object(frappe.db, "set_single_value") as write:
			backup_encryption.apply()
		write.assert_not_called()
