# SPDX-License-Identifier: AGPL-3.0
"""CC-13: a company backup is sealed with that company's own key.

The test calls the product entry points ``encrypt_backup_job`` and ``decrypt_backup_job``.
Two temporary companies get their own Site and their own key. One test file and two records belong
to one backup job.

The test needs no bench. ``frappe`` is a stub. ``frappe.utils.password`` stands in for Frappe's
cipher tool: it uses Fernet when ``cryptography`` is installed. Without it, a keyed stand-in with
the same contract runs. A wrong key fails in both cases. Keys are made at run time.
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))


class ValidationFailed(Exception):
	pass


class PermissionDenied(Exception):
	pass


def new_key():
	while True:
		key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
		if not key.startswith("-"):
			return key


def throw(message, exc=None, title=None):
	raise ValidationFailed(message)


def stand_in_cipher():
	"""Keyed stand-in for Fernet: same call contract, a wrong key fails."""

	def stream(key, nonce, length):
		blocks = bytearray()
		counter = 0
		while len(blocks) < length:
			blocks += hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
			counter += 1
		return bytes(blocks[:length])

	def encrypt(txt, encryption_key=None):
		key = base64.urlsafe_b64decode(encryption_key)
		nonce = os.urandom(16)
		plain = txt.encode("utf-8")
		cipher = bytes(
			left ^ right for left, right in zip(plain, stream(key, nonce, len(plain)), strict=True)
		)
		tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
		return base64.urlsafe_b64encode(nonce + cipher + tag).decode("ascii")

	def decrypt(txt, encryption_key=None, key=None):
		secret = base64.urlsafe_b64decode(encryption_key)
		raw = base64.urlsafe_b64decode(txt)
		nonce, cipher, tag = raw[:16], raw[16:-32], raw[-32:]
		if not hmac.compare_digest(tag, hmac.new(secret, nonce + cipher, hashlib.sha256).digest()):
			throw("Encryption key is invalid!")
		plain = bytes(
			left ^ right for left, right in zip(cipher, stream(secret, nonce, len(cipher)), strict=True)
		)
		return plain.decode("utf-8")

	return encrypt, decrypt


def frappe_cipher():
	try:
		from cryptography.fernet import Fernet, InvalidToken
	except ImportError:
		return stand_in_cipher()

	def encrypt(txt, encryption_key=None):
		return Fernet(encryption_key.encode()).encrypt(txt.encode()).decode()

	def decrypt(txt, encryption_key=None, key=None):
		try:
			return Fernet(encryption_key.encode()).decrypt(txt.encode()).decode()
		except InvalidToken:
			throw("Encryption key is invalid!")

	return encrypt, decrypt


class FakeSite(SimpleNamespace):
	def check_permission(self, permtype):
		if self.name not in self.allowed:
			raise PermissionDenied(self.name)


def fake_frappe(sites):
	module = ModuleType("frappe")
	module.throw = throw
	module._ = lambda text, context=None: text
	module.ValidationError = ValidationFailed
	module.get_doc = lambda doctype, name: sites[name]
	module.__path__ = []
	toolkit = ModuleType("frappe.utils")
	toolkit.__path__ = []
	password = ModuleType("frappe.utils.password")
	password.encrypt, password.decrypt = frappe_cipher()
	return {"frappe": module, "frappe.utils": toolkit, "frappe.utils.password": password}


class CompanyBackupEncryptionTest(unittest.TestCase):
	def setUp(self):
		self.keys = {"a.example.test": new_key(), "b.example.test": new_key()}
		self.allowed = set(self.keys)
		self.sites = {
			name: FakeSite(
				name=name,
				allowed=self.allowed,
				configuration=[SimpleNamespace(key="backup_encryption_key", value=key, type="Password")],
			)
			for name, key in self.keys.items()
		}
		patcher = patch.dict(sys.modules, fake_frappe(self.sites))
		patcher.start()
		self.addCleanup(patcher.stop)
		sys.modules.pop("press_tr.backup_keys", None)
		from press_tr import backup_keys

		self.backup_keys = backup_keys

		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.test_file = Path(folder.name) / "invoice-scan.pdf"
		self.test_file.write_bytes(b"%PDF-1.7 deneme " + os.urandom(64))
		self.records = json.dumps(
			[{"doctype": "Customer", "name": "Deneme A.Ş."}, {"doctype": "Note", "title": "Deneme notu"}],
			ensure_ascii=False,
		).encode("utf-8")

	def seal(self, job_name="CC13-JOB-1"):
		return self.backup_keys.encrypt_backup_job(
			"a.example.test",
			job_name,
			self.records,
			{self.test_file.name: self.test_file.read_bytes()},
		)

	def test_authorized_site_opens_records_and_files(self):
		"""CC-13-A: the authorized environment reads the records and the files."""
		sealed = self.seal()
		serialized = json.dumps(sealed)
		self.assertNotIn(self.keys["a.example.test"], serialized)
		self.assertNotIn("Deneme", serialized)
		self.assertEqual(sealed["job"], "CC13-JOB-1")
		self.assertEqual(set(sealed["files"]), {"invoice-scan.pdf"})

		opened = self.backup_keys.decrypt_backup_job("a.example.test", json.loads(serialized))

		self.assertEqual(opened["job"], "CC13-JOB-1")
		self.assertEqual(opened["records"], self.records)
		self.assertEqual(opened["files"], {"invoice-scan.pdf": self.test_file.read_bytes()})

	def test_reject_incomplete_file_set(self):
		for missing in (None, {}):
			sealed = self.seal()
			if missing is None:
				del sealed["files"]
			else:
				sealed["files"] = missing
			with self.assertRaises(ValidationFailed):
				self.backup_keys.decrypt_backup_job("a.example.test", sealed)

	def test_shared_key_does_not_authorize_another_site(self):
		self.sites["b.example.test"].configuration[0].value = self.keys["a.example.test"]
		sealed = self.seal()
		with self.assertRaises(ValidationFailed):
			self.backup_keys.decrypt_backup_job("b.example.test", sealed)

	def test_other_company_key_cannot_open(self):
		"""CC-13-B: the key of another company does not open the backup."""
		sealed = self.seal()
		with self.assertRaises(ValidationFailed) as raised:
			self.backup_keys.decrypt_backup_job("b.example.test", sealed)
		message = str(raised.exception)
		for key in self.keys.values():
			self.assertNotIn(key, message)

	def test_user_without_site_permission_gets_no_key(self):
		sealed = self.seal()
		self.allowed.discard("a.example.test")
		with self.assertRaises(PermissionDenied):
			self.backup_keys.decrypt_backup_job("a.example.test", sealed)

	def test_part_from_another_job_is_rejected(self):
		first = self.seal("CC13-JOB-1")
		second = self.seal("CC13-JOB-2")
		first["records"] = second["records"]
		with self.assertRaises(ValidationFailed):
			self.backup_keys.decrypt_backup_job("a.example.test", first)

	def test_site_without_valid_key_cannot_seal(self):
		self.sites["a.example.test"].configuration[0].value = "*******"
		with self.assertRaises(ValidationFailed) as raised:
			self.seal()
		self.assertIn("a.example.test", str(raised.exception))


if __name__ == "__main__":
	unittest.main()
