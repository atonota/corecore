# SPDX-License-Identifier: MIT
"""Backup algorithm and key source behind one interface (CC-P279).

A backup is sealed by ``encrypt_backup_bytes`` and opened by ``decrypt_backup_bytes``. Both ask a ``KeyProvider``
for the key and take the algorithm from an allow list.

The site chooses the provider in its own ``site_config.json``:

- ``backup_key_provider`` names the provider. Without it the ``site`` provider is used.
  A provider with settings is written as ``{"name": "company_vault", "key_ref": "kms/backups"}``.
- ``backup_encryption_algorithm`` names the algorithm. Without it ``aes-256-gcm`` is used.
- ``tenant_data_region`` names the data region of the company, for example ``"tr"``.

The default ``site`` provider uses the key Frappe already uses for this site's backups:
``backup_encryption_key`` in the site's own ``site_config.json``. Backups that exist keep opening
with that key. The provider refuses a key that ``common_site_config.json`` also holds, because
every site on the bench reads that file.

A company app adds its own key vault through the ``backup_key_providers`` hook, for example
``backup_key_providers = {"company_vault": "company_app.backup_keys.vault_provider"}``. The
factory gets the provider settings of the site and returns a ``KeyProvider``. A provider outside
the site's own file is used only when its region equals ``tenant_data_region``. Without a tenant
region it is refused, because nothing proves where its key lives.

Every sealed output records the format, the algorithm, the provider and the key id. The key is
fetched for each call and is never written to a file, a log or the sealed output.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
from abc import ABC, abstractmethod
from typing import Protocol

FORMAT = "platform_core.backup/1"
KEY_NAME = "backup_encryption_key"
PROVIDER_SETTING = "backup_key_provider"
ALGORITHM_SETTING = "backup_encryption_algorithm"
REGION_SETTING = "tenant_data_region"
PROVIDER_HOOK = "backup_key_providers"
SITE_PROVIDER = "site"

# The allow list starts with FIPS-approved algorithms. AES-256 (FIPS 197) in GCM mode
# (NIST SP 800-38D) authenticates the header too. Local algorithms such as SM4 or GOST are not
# in scope and need no package here.
ALLOWED_ALGORITHMS: tuple[str, ...] = ("aes-256-gcm",)
DEFAULT_ALGORITHM = ALLOWED_ALGORITHMS[0]
NONCE_BYTES = 12
MAX_REGION_LENGTH = 64
_KEY_FORM = re.compile(r"[A-Za-z0-9_-]{43}=")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_UNSET = object()


class KeyProviderRefusedError(Exception):
	"""The selected key source may not be used for this site."""


class AlgorithmNotAllowedError(Exception):
	"""The algorithm is not in the allow list."""


class BackupKeyMismatchError(Exception):
	"""The backup was not sealed with the key of the selected provider, or it was changed."""


class KeyProvider(ABC):
	"""A source of the backup key. Implementations hand out the key and never store it."""

	name: str = ""
	#: True only for the provider whose key lives in the site's own files.
	inside_site: bool = False

	@abstractmethod
	def region(self) -> str | None:
		"""The data region where the key lives, or None when the provider does not know it."""

	@abstractmethod
	def fetch_key(self) -> str:
		"""The key: 32 random bytes in URL-safe base64."""

	def key_id_for(self, key: str) -> str:
		"""The id of ``key``. It names the key and does not reveal it."""
		return f"{self.name}:{_fingerprint(key)}"

	def key_id(self) -> str:
		"""The id of the key this provider hands out now."""
		return self.key_id_for(self.fetch_key())


class KeyVaultClient(Protocol):
	"""The client of a company key vault. The company app supplies the real connection."""

	def fetch(self, key_ref: str) -> str: ...


def _read_json(path: str) -> dict:
	"""The settings in ``path``. A missing file holds none. A broken file is refused."""
	try:
		with open(path, encoding="utf-8") as stream:
			config = json.load(stream)
	except FileNotFoundError:
		return {}
	except (OSError, ValueError) as error:
		raise KeyProviderRefusedError(f"The file {os.path.basename(path)} cannot be read.") from error
	if not isinstance(config, dict):
		raise KeyProviderRefusedError(f"The file {os.path.basename(path)} is not valid.")
	return config


def _own_config(frappe) -> dict:
	"""The site's own site_config.json. ``frappe.conf`` also holds the bench-wide file."""
	return _read_json(frappe.get_site_path("site_config.json"))


def _common_config(frappe) -> dict:
	return _read_json(os.path.join(frappe.local.sites_path, "common_site_config.json"))


class SiteKeyProvider(KeyProvider):
	"""The key Frappe uses today: ``backup_encryption_key`` in the site's own site_config.json."""

	name = SITE_PROVIDER
	inside_site = True

	def __init__(self, frappe_module=None):
		self._frappe = frappe_module

	def _module(self):
		if self._frappe is None:
			import frappe

			self._frappe = frappe
		return self._frappe

	def fetch_key(self) -> str:
		frappe = self._module()
		key = _own_config(frappe).get(KEY_NAME)
		if not _usable_key(key):
			raise KeyProviderRefusedError(
				"The site has no usable backup_encryption_key in its own site_config.json."
			)
		if key == _common_config(frappe).get(KEY_NAME):
			raise KeyProviderRefusedError(
				"The backup_encryption_key of the site is also in common_site_config.json."
			)
		return key

	def region(self) -> str | None:
		return None


class VaultKeyProvider(KeyProvider):
	"""A key held in a company key vault. The key is requested for each use."""

	def __init__(self, *, name: str, client: KeyVaultClient, key_ref: str, region: str | None):
		if not isinstance(name, str) or not _NAME.fullmatch(name) or name == SITE_PROVIDER:
			raise KeyProviderRefusedError("The key vault provider needs its own name.")
		if not isinstance(key_ref, str) or not key_ref.strip():
			raise KeyProviderRefusedError("The key vault provider needs a key_ref setting.")
		if not callable(getattr(client, "fetch", None)):
			raise KeyProviderRefusedError("The key vault provider needs a client with a fetch method.")
		self.name = name
		self._client = client
		self._key_ref = key_ref
		self._region = region

	def key_id_for(self, key: str) -> str:
		# The reference names the vault entry. The fingerprint names its version, so a rotated
		# key under the same reference gets a new id.
		return f"{self.name}:{self._key_ref}:{_fingerprint(key)}"

	def region(self) -> str | None:
		return self._region

	def fetch_key(self) -> str:
		key = self._client.fetch(self._key_ref)
		if not _usable_key(key):
			raise KeyProviderRefusedError("The key vault returned a key in another form.")
		return key


def _usable_key(key) -> bool:
	if not isinstance(key, str) or key.startswith("-") or not _KEY_FORM.fullmatch(key):
		return False
	try:
		return len(base64.urlsafe_b64decode(key)) == 32
	except ValueError:  # binascii.Error is a ValueError
		return False


def _fingerprint(key: str) -> str:
	return hashlib.sha256(f"{FORMAT}:key-id:{key}".encode()).hexdigest()[:24]


def _region(code) -> str | None:
	if not isinstance(code, str):
		return None
	cleaned = code.strip().lower()
	if not cleaned or len(cleaned) > MAX_REGION_LENGTH or not cleaned.isascii():
		return None
	return cleaned


def allowed_algorithm(name) -> str:
	"""Return ``name`` when it is in the allow list. Refuse every other value."""
	if not isinstance(name, str) or name not in ALLOWED_ALGORITHMS:
		raise AlgorithmNotAllowedError("The backup encryption algorithm is not in the allow list.")
	return name


def _provider_setting(config: dict) -> tuple[str, dict]:
	setting = config.get(PROVIDER_SETTING)
	if setting is None:
		return SITE_PROVIDER, {}
	if isinstance(setting, str):
		setting = {"name": setting}
	if not isinstance(setting, dict) or not isinstance(setting.get("name"), str):
		raise KeyProviderRefusedError("The backup_key_provider setting is not valid.")
	return setting["name"], dict(setting)


def _registered_factory(frappe, name: str):
	hooks = frappe.get_hooks(PROVIDER_HOOK) or {}
	paths = hooks.get(name) if isinstance(hooks, dict) else None
	if isinstance(paths, str):
		paths = [paths]
	if not paths:
		raise KeyProviderRefusedError(f"No installed app provides the backup key provider {name}.")
	return frappe.get_attr(paths[-1])


def check_region(provider, tenant_region) -> KeyProvider:
	"""Refuse a provider whose key lives outside the tenant's data region."""
	if not isinstance(provider, KeyProvider):
		raise KeyProviderRefusedError("The backup key provider is not a KeyProvider.")
	if isinstance(provider, SiteKeyProvider):
		return provider
	if provider.inside_site:
		raise KeyProviderRefusedError("Only the site provider keeps its key inside the site.")
	tenant = _region(tenant_region)
	if tenant is None:
		raise KeyProviderRefusedError(
			"The site has no tenant_data_region, so a key source outside the site is refused."
		)
	if _region(provider.region()) != tenant:
		raise KeyProviderRefusedError("The key source is outside the data region of the tenant.")
	return provider


def _checked(frappe, config: dict, provider: KeyProvider | None) -> KeyProvider:
	"""The given or the selected provider, after the region check of this site."""
	if provider is None:
		name, setting = _provider_setting(config)
		if name == SITE_PROVIDER:
			provider = SiteKeyProvider(frappe)
		else:
			provider = _registered_factory(frappe, name)(setting)
			if getattr(provider, "name", None) != name:
				raise KeyProviderRefusedError(f"The backup key provider {name} is not valid.")
	return check_region(provider, config.get(REGION_SETTING))


def selected_provider() -> KeyProvider:
	"""The key provider the site selected, after the region check.

	The provider, the algorithm and the tenant region come only from the site's own file. A
	value in common_site_config.json would apply to every tenant on the bench.
	"""
	import frappe

	return _checked(frappe, _own_config(frappe), None)


def _header(algorithm: str, provider: str, key_id: str) -> dict:
	return {"format": FORMAT, "algorithm": algorithm, "provider": provider, "key_id": key_id}


def _associated(header: dict) -> bytes:
	return json.dumps(header, sort_keys=True, separators=(",", ":")).encode()


def _aes_gcm(key: str):
	from cryptography.hazmat.primitives.ciphers.aead import AESGCM

	return AESGCM(base64.urlsafe_b64decode(key))


def encrypt_backup_bytes(backup_bytes: bytes, algorithm=_UNSET, provider: KeyProvider | None = None) -> dict:
	"""Encrypt ``backup_bytes`` with the selected provider and algorithm. The output names both."""
	if not isinstance(backup_bytes, (bytes, bytearray)):
		raise TypeError("encrypt_backup_bytes takes bytes.")
	import frappe

	config = _own_config(frappe)
	if algorithm is _UNSET:
		algorithm = config.get(ALGORITHM_SETTING) or DEFAULT_ALGORITHM
	algorithm = allowed_algorithm(algorithm)
	provider = _checked(frappe, config, provider)
	# One fetch per call: the id in the header always names the key that encrypts.
	key = provider.fetch_key()
	header = _header(algorithm, provider.name, provider.key_id_for(key))
	nonce = os.urandom(NONCE_BYTES)
	cipher_text = _aes_gcm(key).encrypt(nonce, bytes(backup_bytes), _associated(header))
	return {
		**header,
		"nonce": base64.b64encode(nonce).decode("ascii"),
		"ciphertext": base64.b64encode(cipher_text).decode("ascii"),
	}


def decrypt_backup_bytes(sealed: dict, provider: KeyProvider | None = None) -> bytes:
	"""Decrypt a backup sealed by ``encrypt_backup_bytes`` with the key of the selected provider."""
	if not isinstance(sealed, dict) or sealed.get("format") != FORMAT:
		raise BackupKeyMismatchError("This is not a sealed backup of this format.")
	algorithm = allowed_algorithm(sealed.get("algorithm"))
	import frappe

	provider = _checked(frappe, _own_config(frappe), provider)
	key = provider.fetch_key()
	header = _header(algorithm, sealed.get("provider"), sealed.get("key_id"))
	if header["provider"] != provider.name or header["key_id"] != provider.key_id_for(key):
		raise BackupKeyMismatchError("The backup was sealed with another key. Choose the site that made it.")
	from cryptography.exceptions import InvalidTag

	try:
		nonce = base64.b64decode(sealed.get("nonce"), validate=True)
		cipher_text = base64.b64decode(sealed.get("ciphertext"), validate=True)
		return _aes_gcm(key).decrypt(nonce, cipher_text, _associated(header))
	except (InvalidTag, binascii.Error, TypeError, ValueError) as error:
		raise BackupKeyMismatchError("The backup does not open with the key of this site.") from error
