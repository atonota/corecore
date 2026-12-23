# SPDX-License-Identifier: MIT
"""G-49: every site encrypts its backups with a key that the backup tool accepts.

Frappe encrypts a backup only when "Encrypt Backups" is on in System Settings, and nothing in
Frappe turns it on. A site without a backup key gets one from Frappe at its first backup. One such
key in 64 begins with "-". GnuPG reads that key as an option and stops, and Frappe then leaves
the backup unencrypted under a file name that says it is encrypted.

`apply` runs on install and after every migration. It writes the key first and turns the setting
on after that, so no backup starts with the setting on and no key. Only a missing key gets
a new value. If a key starts with a dash, the operator must recover it first. Every existing key
stays, because backups that exist may open only with it. The key goes to no log and no message.
Frappe takes an empty or false value for a missing key, and so does `apply`.

The key must be in the site's own `site_config.json`. `frappe.conf` also holds what
`common_site_config.json` supplies, and every site on the bench reads that file. A site that would
take its key from there stops here: `apply` neither writes a key nor turns the setting on. A site
whose own file holds a copy of that key stops in the same way: the key is not the site's alone.

Only the owner of the site's own file may read it, because the key is in it. `apply` sets the
file to mode 0600 before it reads or writes a key. When it cannot, it stops. Frappe writes the
key into the file that is there, so the file is closed to the other accounts while the key is
written. While Frappe writes, the mask of the run also closes every new file to them: a writer
that would put a new file in the place of the old one makes a file that is closed from its
first byte on. No step after the write has to close the file, and none could: the key would be
in it by then.

Frappe puts the key into a shell command as it is. Only a key in the form Frappe writes is sure
to reach GnuPG whole: 32 random bytes in URL-safe base64. Other text can reach it in parts, and a
key that is not text may not reach it at all. `apply` stops at such a key and leaves it in place,
because a kept backup may still open only with it and only the operator knows that.
"""

import base64
import json
import os
import re
import stat
from contextlib import contextmanager

import frappe
from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache
from frappe.installer import update_site_config

KEY_NAME = "backup_encryption_key"
SETTING = "encrypt_backup"
# The mode of a file that only its owner reads and writes. The live trial of G-49 takes no other.
PRIVATE_MODE = 0o600
# What `own_key_state` answers.
NO_KEY, UNUSABLE, SHARED, USABLE = "no key", "unusable", "shared", "usable"
OPEN_KEY_FILE = (
	"The backup key of this site is in its site_config.json, and the run could not close that "
	"file to the other accounts on the server. Set the mode of the file to 0600. "
	"Then run the installation or the migration again."
)
SHARED_KEY = (
	"The backup key of this site is the key in common_site_config.json, and every site "
	"on the bench reads that file. First keep that key in the secret store, and find the sites and "
	"the kept backups that it encrypted: those backups open only with it. Do not copy it into a "
	"site_config.json: two sites must never hold the same key. Remove it from "
	"common_site_config.json, and from every site_config.json that holds a copy of it. "
	"Then run the installation or the migration again on each of those sites: the run writes "
	"a new key of its own for each site."
)
UNUSABLE_KEY = (
	"The backup key in the site_config.json of this site is not in the form the backup tool "
	"writes: 32 random bytes in URL-safe base64. The command that encrypts a backup may not take "
	"such a key whole, so a backup may be unencrypted or may open with other text. The key was left "
	"as it is. First keep it in the secret store if a kept backup may need it. Then write a key in "
	"that form in its place, or remove it so that the next run writes one. "
	"Then run the installation or the migration again."
)


def encrypts_nothing(key) -> bool:
	"""True when Frappe would not use `key`, or GnuPG would read it as an option."""
	return not key or str(key).startswith("-")


def has_the_written_form(key) -> bool:
	"""True for a key in the form Frappe writes: 32 bytes in URL-safe base64, 43 signs and "="."""
	return isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}=", key) is not None


def new_key() -> str:
	"""A key in the form Frappe writes, 32 random bytes in URL-safe base64, without "-" in front."""
	while True:
		key = base64.urlsafe_b64encode(os.urandom(32)).decode()
		if not key.startswith("-"):
			return key


def common_file_key():
	"""The key in `common_site_config.json` itself, or nothing when the file or the key is missing."""
	common_file = os.path.join(frappe.local.sites_path, "common_site_config.json")
	try:
		with open(common_file, encoding="utf-8") as stream:
			return json.load(stream).get(KEY_NAME)
	except FileNotFoundError:
		return None


# What the mask of the run takes from a new file: every right of the group and of the others.
CLOSED_TO_OTHERS = 0o077


@contextmanager
def new_files_closed_to_others():
	"""Make every file that the run creates a file of its owner alone, from its first byte on.

	The mask belongs to the whole process. `apply` runs in an installation or a migration, and
	nothing else creates files in that process at the same time.
	"""
	mask_before = os.umask(CLOSED_TO_OTHERS)
	try:
		yield
	finally:
		os.umask(mask_before)


def close_own_file() -> None:
	"""Leave the site's own file to its owner alone, or stop: the backup key is in that file."""
	own_file = frappe.get_site_path("site_config.json")
	try:
		if stat.S_IMODE(os.stat(own_file).st_mode) != PRIVATE_MODE:
			os.chmod(own_file, PRIVATE_MODE)
	except OSError as error:
		raise frappe.ValidationError(OPEN_KEY_FILE) from error


def own_key_state() -> str:
	"""What the key in the site's own file is: NO_KEY, UNUSABLE, SHARED or USABLE.

	NO_KEY also stands for a key that encrypts nothing. SHARED stands for a key that the common
	file holds too, in whatever form: the operator must first find the sites and the kept backups
	of that key. Only this function and `common_file_key` hold a key, so an error further on in
	`apply` cannot show it.
	"""
	with open(frappe.get_site_path("site_config.json"), encoding="utf-8") as stream:
		key = json.load(stream).get(KEY_NAME)
	if not key:
		return NO_KEY
	if isinstance(key, str) and key.startswith("-"):
		return UNUSABLE
	if key == common_file_key():
		return SHARED
	return USABLE if has_the_written_form(key) else UNUSABLE


def apply(_args=None) -> None:
	"""Give the site a usable backup key of its own, then turn backup encryption on."""
	close_own_file()
	state = own_key_state()
	if state == UNUSABLE:
		raise frappe.ValidationError(UNUSABLE_KEY)
	if state == SHARED:
		raise frappe.ValidationError(SHARED_KEY)
	if state == NO_KEY:
		if not encrypts_nothing(frappe.conf.get(KEY_NAME)):
			# The site's own file wins over the common file, so this key is the common one.
			raise frappe.ValidationError(SHARED_KEY)
		# The write also changes `frappe.conf` of this process, where a backup reads the key.
		with new_files_closed_to_others():
			update_site_config(KEY_NAME, new_key())
	if not frappe.db.get_single_value("System Settings", SETTING):
		frappe.db.set_single_value("System Settings", SETTING, 1)
		clear_system_settings_cache()
