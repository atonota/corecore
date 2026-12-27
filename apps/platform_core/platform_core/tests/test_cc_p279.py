# SPDX-License-Identifier: MIT
"""CC-P279: the backup algorithm and the key source sit behind one interface.

Expected behaviour comes from task CC-P279:

- CC-P279-A: the company selects a stand-in key vault provider. The key comes from the vault and
  is never written to a file.
- CC-P279-B: an algorithm outside the allow list is requested. The request is refused.
- CC-P279-C: the default provider is selected. Existing backups open with the same key.

Further rules of the task: every sealed output records the algorithm name and the key id, and a
key source outside the tenant's data region is refused.

Each test opens its own "cc-p279" test site in a temporary bench folder with its own
site_config.json. ``frappe`` is a stub. The vault is a stand-in, so no real service is called.
The calls go through the product entry points ``encrypt_backup_bytes`` and ``decrypt_backup_bytes`` of
``platform_core.sdk.key_provider``. The cipher is the real AES-256-GCM of ``cryptography``,
which Frappe installs.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
	import cryptography
except ImportError:  # pragma: no cover - Frappe always installs cryptography.
	cryptography = None

SITE = "cc-p279.test"
VAULT_HOOK = "platform_core.tests.test_cc_p279.stand_in_vault"
BACKUP = b"-- cc-p279 sample backup\nINSERT INTO tabNote VALUES ('Deneme notu');\n"


def new_key() -> str:
	while True:
		key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
		if not key.startswith("-"):
			return key


class StandInVaultClient:
	"""A key vault of the company. It hands out a key and counts each request."""

	def __init__(self):
		self.key = new_key()
		self.requests: list[str] = []

	def fetch(self, key_ref: str) -> str:
		self.requests.append(key_ref)
		return self.key


VAULT = StandInVaultClient()
VAULT_REGION = {"value": "tr"}


def stand_in_vault(config):
	"""Factory that a company app names in its ``backup_key_providers`` hook."""
	from platform_core.sdk.key_provider import VaultKeyProvider

	return VaultKeyProvider(
		name="company_vault",
		client=VAULT,
		key_ref=config.get("key_ref"),
		region=VAULT_REGION["value"],
	)


class TestSite:
	"""A separate test site in its own temporary bench folder."""

	def __init__(self, config: dict, common: dict | None = None):
		self.folder = tempfile.TemporaryDirectory()
		self.sites = Path(self.folder.name)
		self.site = self.sites / SITE
		self.site.mkdir()
		self.config_file = self.site / "site_config.json"
		self.config_file.write_text(json.dumps(config), encoding="utf-8")
		(self.sites / "common_site_config.json").write_text(json.dumps(common or {}), encoding="utf-8")

	def frappe(self, hooks: dict) -> SimpleNamespace:
		config = json.loads(self.config_file.read_text(encoding="utf-8"))
		return SimpleNamespace(
			conf=SimpleNamespace(get=config.get),
			local=SimpleNamespace(sites_path=str(self.sites), site=SITE),
			get_site_path=lambda *parts: str(self.site.joinpath(*parts)),
			get_hooks=lambda name, default=None: hooks.get(name, default),
			get_attr=_get_attr,
			ValidationError=ValueError,
		)

	def files_text(self) -> str:
		return "".join(path.read_text(errors="ignore") for path in self.sites.rglob("*") if path.is_file())


def _get_attr(path: str):
	module_name, _dot, attribute = path.rpartition(".")
	__import__(module_name)
	return getattr(sys.modules[module_name], attribute)


@unittest.skipIf(cryptography is None, "cryptography is part of every Frappe bench")
class CCP279Test(unittest.TestCase):
	def open_site(self, config, hooks=None, common=None):
		site = TestSite(config, common)
		self.addCleanup(site.folder.cleanup)
		patcher = patch.dict(sys.modules, {"frappe": site.frappe(hooks or {})})
		patcher.start()
		self.addCleanup(patcher.stop)
		sys.modules.pop("platform_core.sdk.key_provider", None)
		from platform_core.sdk import key_provider

		return site, key_provider

	def vault_config(self, **extra):
		return {
			"backup_key_provider": {"name": "company_vault", "key_ref": "kms/backups/cc-p279"},
			"tenant_data_region": "tr",
			**extra,
		}

	def test_cc_p279_a_vault_key_is_fetched_and_never_written(self):
		VAULT.requests.clear()
		VAULT_REGION["value"] = "tr"
		site, key_provider = self.open_site(
			self.vault_config(), hooks={"backup_key_providers": {"company_vault": [VAULT_HOOK]}}
		)
		config_before = site.config_file.read_bytes()

		sealed = key_provider.encrypt_backup_bytes(BACKUP)

		self.assertEqual(VAULT.requests, ["kms/backups/cc-p279"])
		self.assertEqual(sealed["algorithm"], "aes-256-gcm")
		self.assertEqual(sealed["provider"], "company_vault")
		self.assertTrue(sealed["key_id"].startswith("company_vault:kms/backups/cc-p279:"))
		self.assertNotIn(VAULT.key, json.dumps(sealed))
		self.assertNotIn(BACKUP.decode(), json.dumps(sealed))
		self.assertEqual(site.config_file.read_bytes(), config_before)
		self.assertNotIn(VAULT.key, site.files_text())

		self.assertEqual(key_provider.decrypt_backup_bytes(sealed), BACKUP)
		self.assertEqual(len(VAULT.requests), 2)
		self.assertNotIn(VAULT.key, site.files_text())

	def test_cc_p279_a_vault_outside_tenant_region_is_refused(self):
		VAULT.requests.clear()
		VAULT_REGION["value"] = "eu-west"
		self.addCleanup(VAULT_REGION.__setitem__, "value", "tr")
		_site, key_provider = self.open_site(
			self.vault_config(), hooks={"backup_key_providers": {"company_vault": [VAULT_HOOK]}}
		)
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP)
		self.assertEqual(VAULT.requests, [])

	def test_cc_p279_a_external_vault_without_tenant_region_is_refused(self):
		VAULT.requests.clear()
		config = self.vault_config()
		del config["tenant_data_region"]
		_site, key_provider = self.open_site(
			config, hooks={"backup_key_providers": {"company_vault": [VAULT_HOOK]}}
		)
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP)
		self.assertEqual(VAULT.requests, [])

	def test_cc_p279_a_given_vault_outside_tenant_region_is_refused(self):
		VAULT.requests.clear()
		_site, key_provider = self.open_site({"backup_encryption_key": new_key(), "tenant_data_region": "tr"})
		outside = key_provider.VaultKeyProvider(
			name="company_vault", client=VAULT, key_ref="kms/backups/cc-p279", region="us-east"
		)
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP, provider=outside)
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.decrypt_backup_bytes(key_provider.encrypt_backup_bytes(BACKUP), provider=outside)
		self.assertEqual(VAULT.requests, [])

	def test_cc_p279_a_tenant_region_only_in_common_file_is_refused(self):
		VAULT.requests.clear()
		config = self.vault_config()
		del config["tenant_data_region"]
		_site, key_provider = self.open_site(
			config,
			hooks={"backup_key_providers": {"company_vault": [VAULT_HOOK]}},
			common={"tenant_data_region": "tr"},
		)
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP)
		self.assertEqual(VAULT.requests, [])

	def test_cc_p279_a_rotated_vault_key_gets_a_new_key_id(self):
		VAULT_REGION["value"] = "tr"
		_site, key_provider = self.open_site(
			self.vault_config(), hooks={"backup_key_providers": {"company_vault": [VAULT_HOOK]}}
		)
		first = key_provider.encrypt_backup_bytes(BACKUP)
		old_key = VAULT.key
		VAULT.key = new_key()
		self.addCleanup(setattr, VAULT, "key", old_key)
		second = key_provider.encrypt_backup_bytes(BACKUP)
		self.assertNotEqual(first["key_id"], second["key_id"])
		self.assertEqual(key_provider.decrypt_backup_bytes(second), BACKUP)
		with self.assertRaises(key_provider.BackupKeyMismatchError):
			key_provider.decrypt_backup_bytes(first)

	def test_cc_p279_a_unregistered_provider_is_refused(self):
		_site, key_provider = self.open_site(self.vault_config())
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP)

	def test_cc_p279_b_algorithm_outside_allow_list_is_refused(self):
		_site, key_provider = self.open_site({"backup_encryption_key": new_key()})
		self.assertEqual(key_provider.ALLOWED_ALGORITHMS[0], "aes-256-gcm")
		for name in ("sm4-gcm", "gost-kuznyechik", "chacha20-poly1305", "AES-256-GCM ", "", None):
			with self.subTest(algorithm=name), self.assertRaises(key_provider.AlgorithmNotAllowedError):
				key_provider.encrypt_backup_bytes(BACKUP, algorithm=name)

	def test_cc_p279_b_site_algorithm_setting_outside_allow_list_is_refused(self):
		_site, key_provider = self.open_site(
			{"backup_encryption_key": new_key(), "backup_encryption_algorithm": "des-ede3-cbc"}
		)
		with self.assertRaises(key_provider.AlgorithmNotAllowedError):
			key_provider.encrypt_backup_bytes(BACKUP)

	def test_cc_p279_b_sealed_backup_with_unlisted_algorithm_is_not_opened(self):
		_site, key_provider = self.open_site({"backup_encryption_key": new_key()})
		sealed = key_provider.encrypt_backup_bytes(BACKUP)
		sealed["algorithm"] = "sm4-gcm"
		with self.assertRaises(key_provider.AlgorithmNotAllowedError):
			key_provider.decrypt_backup_bytes(sealed)

	def test_cc_p279_c_default_provider_uses_the_site_key(self):
		key = new_key()
		site, key_provider = self.open_site({"backup_encryption_key": key})
		config_before = site.config_file.read_bytes()

		provider = key_provider.selected_provider()
		self.assertIsInstance(provider, key_provider.SiteKeyProvider)
		# Frappe's own backups read the same key, so they open as before.
		self.assertEqual(provider.fetch_key(), key)

		sealed = key_provider.encrypt_backup_bytes(BACKUP)
		self.assertEqual(sealed["algorithm"], "aes-256-gcm")
		self.assertEqual(sealed["provider"], "site")
		self.assertTrue(sealed["key_id"].startswith("site:"))
		self.assertNotIn(key, json.dumps(sealed))
		self.assertEqual(site.config_file.read_bytes(), config_before)

		# A later run on the same site opens the existing backup with the same key.
		sys.modules.pop("platform_core.sdk.key_provider", None)
		from platform_core.sdk import key_provider as reloaded

		self.assertEqual(reloaded.decrypt_backup_bytes(json.loads(json.dumps(sealed))), BACKUP)

	def test_cc_p279_c_backup_of_another_key_does_not_open(self):
		_site, key_provider = self.open_site({"backup_encryption_key": new_key()})
		sealed = key_provider.encrypt_backup_bytes(BACKUP)
		_site, other = self.open_site({"backup_encryption_key": new_key()})
		with self.assertRaises(other.BackupKeyMismatchError):
			other.decrypt_backup_bytes(sealed)
		sealed_key_id_swapped = dict(sealed, key_id=other.selected_provider().key_id())
		with self.assertRaises(other.BackupKeyMismatchError):
			other.decrypt_backup_bytes(sealed_key_id_swapped)

	def test_cc_p279_c_default_provider_refuses_a_shared_key(self):
		shared = new_key()
		_site, key_provider = self.open_site(
			{"backup_encryption_key": shared}, common={"backup_encryption_key": shared}
		)
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP)

	def test_cc_p279_c_broken_site_config_is_refused(self):
		site, key_provider = self.open_site({"backup_encryption_key": new_key()})
		site.config_file.write_text("{not json", encoding="utf-8")
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP)

	def test_cc_p279_c_default_provider_without_site_key_is_refused(self):
		_site, key_provider = self.open_site({})
		with self.assertRaises(key_provider.KeyProviderRefusedError):
			key_provider.encrypt_backup_bytes(BACKUP)


if __name__ == "__main__":
	unittest.main()
