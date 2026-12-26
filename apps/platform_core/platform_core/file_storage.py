# SPDX-License-Identifier: MIT
"""CC-197: an uploaded file goes to the storage area the organization selected.

Each organization has its own site. The site's own `site_config.json` may name a storage area
under `file_storage`. The bench-wide `common_site_config.json` is not read, so one shared value
can never move every organization to the same area.

```json
"file_storage": {"backend": "<registered name>", "...": "settings of that backend"}
```

An app registers a storage backend in its `hooks.py`:

```python
file_storage_backends = {"<registered name>": "my_app.storage.MyStorage"}
```

The backend is a subclass of `FileStorage`. It holds the real connection, for example to an
object store. This module decides where a file goes:

1. No `file_storage` value: Frappe writes the file under the site's own `files` folders.
2. A `file_storage` value: the file goes only to the selected backend. Its key always starts with
   the site name, for example `kurum-a.example.com/private/report.pdf`.
3. The backend is not registered, not reachable or set up wrongly: the upload is refused. The
   file is not written to the site's folders or to any other area.
4. The backend reports a region outside the organization's `data_region` (CC-P270): the upload is
   refused before the backend is reached. The backend reports its region through `region`.

Frappe writes a new file through `File.save_file_on_filesystem` and deletes it through
`File.delete_file_from_filesystem` (`frappe/core/doctype/file/file.py`). The `TenantStorageFile`
extension of File replaces these two steps when the organization selected a storage area.
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote, unquote, urlsplit

import frappe
from frappe import _
from frappe.utils import cint

from platform_core import data_region

SETTING = "file_storage"
HOOK = "file_storage_backends"
URL_SCHEMES = ("http", "https")
# A site name is a host name. Nothing else may open the key of a file.
SITE_NAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\Z")
FOLDERS = {0: "public", 1: "private"}


class StorageUnavailableError(frappe.ValidationError):
	"""The selected storage area cannot take the file. Nothing is written anywhere else."""

	http_status_code = 503


class FileStorage:
	"""A storage area that an app registers under `file_storage_backends`.

	`settings` is the `file_storage` value of the site. `tenant` is the site name. A subclass
	implements the four members below. The product builds every key and every file address, so
	a backend never chooses a path outside the organization.
	"""

	def __init__(self, settings: dict, tenant: str):
		self.settings = settings
		self.tenant = tenant

	@property
	def base_url(self) -> str:
		"""The http or https address under which the stored keys are reached."""
		raise NotImplementedError

	@property
	def region(self) -> str | None:
		"""The region code of the area, such as `eu`.

		By default the `region` entry of the `file_storage` value names it. A subclass must not reach
		the area here: the data region audit reads this value and reaches no target.
		"""
		return self.settings.get("region")

	def check(self) -> None:
		"""Raise `StorageUnavailableError` when the area cannot be reached."""
		raise NotImplementedError

	def put(self, key: str, content: bytes, content_type: str | None) -> None:
		"""Store `content` under `key`."""
		raise NotImplementedError

	def remove(self, key: str) -> None:
		"""Delete the object under `key`."""
		raise NotImplementedError


def unavailable(message: str) -> StorageUnavailableError:
	return StorageUnavailableError(message)


def organization_setting() -> dict | None:
	"""The `file_storage` value of this site's own configuration, or `None`."""
	path = os.path.join(frappe.local.site_path, "site_config.json")
	setting = frappe.get_file_json(path).get(SETTING) if os.path.exists(path) else None
	if setting in (None, "", {}):
		return None
	if not isinstance(setting, dict) or not isinstance(setting.get("backend"), str):
		raise unavailable(_("The storage area of this organization is not set up correctly."))
	return setting


def registered_backends() -> dict[str, str]:
	"""Registered name to class path. The last app that registers a name wins."""
	backends = {}
	for name, paths in (frappe.get_hooks(HOOK) or {}).items():
		backends[name] = paths[-1] if isinstance(paths, list | tuple) else paths
	return backends


def tenant_name() -> str:
	site = frappe.local.site or ""
	if not SITE_NAME.match(site) or ".." in site:
		raise unavailable(_("The storage area of this organization is not set up correctly."))
	return site


def configured_storage() -> FileStorage | None:
	"""The storage area the organization selected, not yet reached, or `None` if it selected none."""
	setting = organization_setting()
	if setting is None:
		return None
	path = registered_backends().get(setting["backend"])
	if not path:
		raise unavailable(_("The storage area of this organization has no connection."))
	backend = frappe.get_attr(path)
	if not (isinstance(backend, type) and issubclass(backend, FileStorage)):
		raise unavailable(_("The storage area of this organization is not set up correctly."))
	storage = backend(settings=dict(setting), tenant=tenant_name())
	base = urlsplit(storage.base_url or "")
	if base.scheme not in URL_SCHEMES or not base.netloc:
		raise unavailable(_("The storage area of this organization is not set up correctly."))
	return storage


def selected_storage(for_removal: bool = False) -> FileStorage | None:
	"""The reachable storage area the organization selected, or `None` if it selected none.

	An area outside the organization's data region is refused before it is reached (CC-P270).
	Removing a file writes no data, so a removal may still reach that area.
	"""
	storage = configured_storage()
	if storage is None:
		return None
	if not for_removal:
		data_region.require_region(storage.settings["backend"], storage.region)
	storage.check()
	return storage


def file_key(tenant: str, file_name: str, is_private) -> str:
	"""The key of a file inside the organization's part of the area."""
	name = file_name or ""
	if not name or name in (".", "..") or any(char in name for char in ("/", "\\", "\0")):
		frappe.throw(_("The file name cannot be stored."), exc=frappe.ValidationError)
	return f"{tenant}/{FOLDERS[1 if cint(is_private) else 0]}/{name}"


def file_url(storage: FileStorage, key: str) -> str:
	return f"{storage.base_url.rstrip('/')}/{quote(key)}"


def key_of(storage: FileStorage, url: str | None) -> str | None:
	"""The key behind a file address, if the address is inside this organization's part."""
	prefix = f"{storage.base_url.rstrip('/')}/"
	if not url or not url.startswith(prefix):
		return None
	key = unquote(url[len(prefix) :])
	parts = key.split("/")
	if len(parts) != 3 or parts[0] != storage.tenant or parts[1] not in FOLDERS.values():
		return None
	if parts[2] in ("", ".", "..") or "\\" in parts[2] or "\0" in parts[2]:
		return None
	return key


class TenantStorageFile:
	"""Extension of File. It calls super(), so the extensions of other apps keep running."""

	def save_file(self, content=None, decode=False, ignore_existing_file_check=False, overwrite=False):
		if organization_setting() is not None:
			# Frappe reuses an earlier copy with the same content, which may lie in the site's own
			# folders. With a selected area every new file is written to that area.
			ignore_existing_file_check = True
			overwrite = False
		return super().save_file(
			content=content,
			decode=decode,
			ignore_existing_file_check=ignore_existing_file_check,
			overwrite=overwrite,
		)

	def save_file_on_filesystem(self):
		storage = selected_storage()
		if storage is None:
			return super().save_file_on_filesystem()
		key = file_key(storage.tenant, self.file_name, self.is_private)
		if isinstance(self._content, str):
			self._content = self._content.encode()
		self.check_content()
		storage.put(key, self._content, self.content_type)
		self.file_url = file_url(storage, key)
		return {"file_name": self.file_name, "file_url": self.file_url}

	def delete_file_from_filesystem(self, only_thumbnail=False):
		if not only_thumbnail and organization_setting() is not None:
			try:
				storage = selected_storage(for_removal=True)
			except StorageUnavailableError:
				# Frappe deletes the file after the commit. The record is gone, so log and go on.
				frappe.log_error(title=_("The stored file could not be deleted."))
				return
			key = key_of(storage, self.file_url)
			if key:
				storage.remove(key)
				return
		return super().delete_file_from_filesystem(only_thumbnail=only_thumbnail)
