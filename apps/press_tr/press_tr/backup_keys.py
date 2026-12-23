"""G-49: check the format of a Site's backup and Fernet keys when the Site is saved.

Press keeps ``backup_encryption_key`` and ``encryption_key`` in the Site configuration table as
Password rows. Press has its own format check, ``Site.validate_encryption_key``, but it never runs:
its condition ``key != "encryption_key" or key != "backup_encryption_key"`` is always true. A
malformed key is then stored, and the site's backups or Password fields cannot be read later.

``validate_site_keys`` runs on every Site validate (``doc_events`` in hooks.py). A valid key is a
Fernet key: 32 random bytes in URL-safe base64, 44 characters with one ``=`` at the end. This is
the form ``Fernet.generate_key()`` and Frappe's ``encryption_key`` use.

The error message names the field only. The key value is never written to a message or a log.
"""

import base64
import binascii
import hashlib
import json
import re

KEY_FIELDS = ("backup_encryption_key", "encryption_key")
# gpg receives this key as a command argument and reads a leading - as an option.
GPG_KEY_FIELD = "backup_encryption_key"
# Press shows this mask instead of a Password value; it is not a new key.
MASK = "*******"
_FERNET_KEY = re.compile(r"[A-Za-z0-9_-]{43}=")


def is_valid_key(value):
	if not isinstance(value, str) or not _FERNET_KEY.fullmatch(value):
		return False
	try:
		return len(base64.urlsafe_b64decode(value)) == 32
	except (binascii.Error, ValueError):
		return False


def validate_site_keys(doc, method=None):
	for row in doc.configuration or ():
		if row.key not in KEY_FIELDS or row.value == MASK:
			continue
		if not is_valid_key(row.value):
			import frappe
			from frappe import _

			frappe.throw(
				_(
					"The {0} value is not a valid key. A valid key is 44 characters of URL-safe "
					"base64 and ends with one = sign. Copy the key again exactly.",
					context="press_tr",
				).format(row.key),
				frappe.ValidationError,
			)
		if row.key == GPG_KEY_FIELD and row.value.startswith("-"):
			import frappe
			from frappe import _

			frappe.throw(
				_(
					"The {0} value begins with a - sign. The backup tool reads such a value as "
					"an option. Generate a new key.",
					context="press_tr",
				).format(row.key),
				frappe.ValidationError,
			)


# CC-13: encrypt a company's backup with that company's own key.
#
# Each company has its own Press Site, and the Site configuration holds its
# ``backup_encryption_key``. The key stays there. A sealed backup holds only cipher text and the job
# name, so a copy of the backup never carries the key that opens it.
#
# The cipher is Frappe's own tool, ``frappe.utils.password.encrypt`` and ``decrypt``, given the
# company key. This module adds no new encryption method.
#
# Every part of a backup, the records and each file, names its job inside the cipher text. Opening
# checks this name, so a part from another backup job cannot be mixed in.

BACKUP_FORMAT = 1
RECORDS_PART = "records"
FILE_PART_PREFIX = "file:"


class CompanyBackupKeys:
	"""Read a company's backup key from its Site, after a server-side permission check."""

	def __init__(self, frappe_module):
		self.frappe = frappe_module

	def key_for(self, site_name):
		from frappe import _

		site_doc = self.frappe.get_doc("Site", site_name)
		# Only a user who may change the company's Site may use its backup key.
		site_doc.check_permission("write")
		for row in site_doc.configuration or ():
			if row.key == GPG_KEY_FIELD and is_valid_key(row.value):
				return row.value
		self.frappe.throw(
			_(
				"The site {0} has no valid backup_encryption_key. Add the key in the site "
				"configuration first.",
				context="press_tr",
			).format(site_name),
			self.frappe.ValidationError,
		)


class CompanyBackupCipher:
	"""Seal and open one backup job with the key of one company."""

	def __init__(self, keys, encrypt, decrypt, frappe_module):
		self.keys = keys
		self.encrypt = encrypt
		self.decrypt = decrypt
		self.frappe = frappe_module

	@staticmethod
	def _manifest(site_name, parts):
		"""Bind each stored file to this site's encrypted record set."""
		return json.dumps(
			{
				"site": site_name,
				"part": RECORDS_PART,
				"files": {name: hashlib.sha256(token.encode()).hexdigest() for name, token in parts.items()},
			},
			sort_keys=True,
		)

	def seal(self, site_name, job_name, records, files):
		key = self.keys.key_for(site_name)
		parts = {
			name: self._seal_part(key, job_name, FILE_PART_PREFIX + name, content)
			for name, content in files.items()
		}
		return {
			"format": BACKUP_FORMAT,
			"job": job_name,
			"records": self._seal_part(key, job_name, self._manifest(site_name, parts), records),
			"files": parts,
		}

	def open(self, site_name, sealed):
		if not isinstance(sealed, dict) or sealed.get("format") != BACKUP_FORMAT:
			self._fail()
		key = self.keys.key_for(site_name)
		job_name = sealed.get("job")
		parts = sealed.get("files")
		if not isinstance(parts, dict) or not all(
			isinstance(name, str) and isinstance(token, str) for name, token in parts.items()
		):
			self._fail()
		manifest = self._manifest(site_name, parts)
		return {
			"job": job_name,
			"records": self._open_part(key, job_name, manifest, sealed.get("records")),
			"files": {
				name: self._open_part(key, job_name, FILE_PART_PREFIX + name, token)
				for name, token in parts.items()
			},
		}

	def _seal_part(self, key, job_name, part, content):
		envelope = json.dumps(
			{"job": job_name, "part": part, "content": base64.b64encode(content).decode("ascii")},
			sort_keys=True,
		)
		return self.encrypt(envelope, encryption_key=key)

	def _open_part(self, key, job_name, part, token):
		if not isinstance(token, str):
			self._fail()
		try:
			envelope = json.loads(self.decrypt(token, encryption_key=key))
		except (self.frappe.ValidationError, ValueError, TypeError):
			self._fail()
		if envelope.get("job") != job_name or envelope.get("part") != part:
			self._fail()
		return base64.b64decode(envelope["content"], validate=True)

	def _fail(self):
		from frappe import _

		# The message names no key and no content.
		self.frappe.throw(
			_(
				"This backup cannot be opened with the key of this site. Choose the site that "
				"made the backup.",
				context="press_tr",
			),
			self.frappe.ValidationError,
		)


def company_backup_cipher():
	import frappe
	from frappe.utils.password import decrypt, encrypt

	return CompanyBackupCipher(CompanyBackupKeys(frappe), encrypt, decrypt, frappe)


def encrypt_backup_job(site_name, job_name, records, files):
	"""Seal the records and files of one backup job with the key of ``site_name``."""
	return company_backup_cipher().seal(site_name, job_name, records, files)


def decrypt_backup_job(site_name, sealed):
	"""Open a sealed backup job with the key of ``site_name``. Another company's key fails."""
	return company_backup_cipher().open(site_name, sealed)
