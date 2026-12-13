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

The key must be in the site's own `site_config.json`. `frappe.conf` also holds what
`common_site_config.json` supplies, and every site on the bench reads that file. A site that would
take its key from there stops here: `apply` neither writes a key nor turns the setting on.
"""

import base64
import json
import os

import frappe
from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache
from frappe.installer import update_site_config

KEY_NAME = "backup_encryption_key"
SETTING = "encrypt_backup"
SHARED_KEY = (
	"This site has no backup key of its own. common_site_config.json supplies one, and every site "
	"on the bench reads that file. Move the key into the site_config.json of the site whose backups "
	"it encrypted, or remove it from common_site_config.json. Then run the migration again."
)


def encrypts_nothing(key) -> bool:
	"""True when Frappe would not use `key`, or GnuPG would read it as an option."""
	return not key or str(key).startswith("-")


def new_key() -> str:
	"""A key in the form Frappe writes, 32 random bytes in URL-safe base64, without "-" in front."""
	while True:
		key = base64.urlsafe_b64encode(os.urandom(32)).decode()
		if not key.startswith("-"):
			return key


def own_key():
	"""The key in the site's own file, or None."""
	with open(frappe.get_site_path("site_config.json"), encoding="utf-8") as stream:
		return json.load(stream).get(KEY_NAME)


def apply(_args=None) -> None:
	"""Give the site a usable backup key of its own, then turn backup encryption on."""
	if encrypts_nothing(own_key()):
		if not encrypts_nothing(frappe.conf.get(KEY_NAME)):
			# The site's own file wins over the common file, so this usable key is the common one.
			raise frappe.ValidationError(SHARED_KEY)
		# The write also changes `frappe.conf` of this process, where a backup reads the key.
		update_site_config(KEY_NAME, new_key())
	if not frappe.db.get_single_value("System Settings", SETTING):
		frappe.db.set_single_value("System Settings", SETTING, 1)
		clear_system_settings_cache()
