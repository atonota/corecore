# SPDX-License-Identifier: MIT
"""G-49: every site encrypts its backups with a key that the backup tool accepts.

Frappe encrypts a backup only when "Encrypt Backups" is on in System Settings, and nothing in
Frappe turns it on. A site without a backup key gets one from Frappe at its first backup. One such
key in 64 begins with "-". GnuPG reads that key as an option and stops, and Frappe then leaves
the backup unencrypted under a file name that says it is encrypted.

`apply` runs on install and after every migration. It writes the key first and turns the setting
on after that, so no backup starts with the setting on and no key. Only a missing key and a key
that begins with "-" get a new value: no backup was ever encrypted with either. Every other key
stays, because backups that exist may open only with it. The key goes to no log and no message.
Frappe takes an empty or false value for a missing key, and so does `apply`.

The key must be in the site's own `site_config.json`. `frappe.conf` also holds what
`common_site_config.json` supplies, and every site on the bench reads that file. A site that would
take its key from there stops here: `apply` neither writes a key nor turns the setting on. A site
whose own file holds a copy of that key stops in the same way: the key is not the site's alone.

Frappe puts the key into a shell command as it is. Only a key in the form Frappe writes is sure
to reach GnuPG whole: 32 random bytes in URL-safe base64. Other text can reach it in parts, and a
key that is not text may not reach it at all. `apply` stops at such a key and leaves it in place,
because a kept backup may still open only with it and only the operator knows that.
"""

import base64
import json
import os
import re

import frappe
from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache
from frappe.installer import update_site_config

KEY_NAME = "backup_encryption_key"
SETTING = "encrypt_backup"
# What `own_key_state` answers.
NO_KEY, UNUSABLE, SHARED, USABLE = "no key", "unusable", "shared", "usable"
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


def own_key_state() -> str:
	"""What the key in the site's own file is: NO_KEY, UNUSABLE, SHARED or USABLE.

	NO_KEY also stands for a key that encrypts nothing. SHARED stands for a usable key that the
	common file holds too. Only this function and `common_file_key` hold a key, so an error
	further on in `apply` cannot show it.
	"""
	with open(frappe.get_site_path("site_config.json"), encoding="utf-8") as stream:
		key = json.load(stream).get(KEY_NAME)
	if encrypts_nothing(key) and (not key or isinstance(key, str)):
		return NO_KEY
	if not has_the_written_form(key):
		return UNUSABLE
	return SHARED if key == common_file_key() else USABLE


def apply(_args=None) -> None:
	"""Give the site a usable backup key of its own, then turn backup encryption on."""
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
		update_site_config(KEY_NAME, new_key())
	if not frappe.db.get_single_value("System Settings", SETTING):
		frappe.db.set_single_value("System Settings", SETTING, 1)
		clear_system_settings_cache()
