# SPDX-License-Identifier: MIT
"""CC-P270: a backup copy goes only to a backup target inside the organization's data region.

The site's own `site_config.json` may name a backup target. The bench-wide
`common_site_config.json` is not read.

```json
"backup_target": {"backend": "<registered name>", "region": "tr", "...": "settings of that backend"}
```

An app registers a backup target in its `hooks.py`:

```python
backup_target_backends = {"<registered name>": "my_app.backup.MyBackupTarget"}
```

The backend is a subclass of `BackupTarget`. It holds the real connection, for example to an
object store, and reports its region through `region`. `copy_backup_files` is the only way to write to
the target. It refuses a target outside `data_region` before the target is reached, and it builds
every key under the site name, so a backend never chooses a path outside the organization.

TEN-12: `fetch_backup_files` is the only way to read a backup back from the target before a restore.
It takes only keys under the site's own name, so one company can never restore the backup of another
company over its records. A System Manager of the site may call it. The file goes into the site's own
`private/backups` folder and never replaces a file there.

Frappe writes the backup files under the site's own `private/backups` folder. This module does not
make backups and runs no scheduled job. The caller hands it the files to copy.
"""

from __future__ import annotations

import os
import tempfile

import frappe
from frappe import _

from platform_core import data_region
from platform_core.file_storage import tenant_name

SETTING = "backup_target"
HOOK = "backup_target_backends"
RESTORE_ROLE = "System Manager"


class BackupTargetUnavailableError(frappe.ValidationError):
	"""The backup target cannot take the copy. Nothing is written anywhere else."""

	http_status_code = 503


class BackupTarget:
	"""A backup target that an app registers under `backup_target_backends`.

	`settings` is the `backup_target` value of the site. `tenant` is the site name.
	"""

	def __init__(self, settings: dict, tenant: str):
		self.settings = settings
		self.tenant = tenant

	@property
	def region(self) -> str | None:
		"""The region code of the target. By default the `region` entry of the setting names it.

		A subclass must not reach the target here: the data region audit reads this value.
		"""
		return self.settings.get("region")

	def check(self) -> None:
		"""Raise `BackupTargetUnavailableError` when the target cannot be reached."""
		raise NotImplementedError

	def put(self, key: str, path: str) -> None:
		"""Copy the file at `path` to the target under `key`."""
		raise NotImplementedError

	def get(self, key: str, path: str) -> None:
		"""Copy the object under `key` to the new file at `path`."""
		raise NotImplementedError


def _not_set_up() -> BackupTargetUnavailableError:
	return BackupTargetUnavailableError(_("The backup target of this organization is not set up correctly."))


def configured_target() -> BackupTarget | None:
	"""The backup target the organization selected, not yet reached, or `None`."""
	setting = data_region.own_site_config().get(SETTING)
	if setting in (None, "", {}):
		return None
	if not isinstance(setting, dict) or not isinstance(setting.get("backend"), str):
		raise _not_set_up()
	path = None
	for name, paths in (frappe.get_hooks(HOOK) or {}).items():
		if name == setting["backend"]:
			path = paths[-1] if isinstance(paths, list | tuple) else paths
	if not path:
		raise BackupTargetUnavailableError(_("The backup target of this organization has no connection."))
	backend = frappe.get_attr(path)
	if not (isinstance(backend, type) and issubclass(backend, BackupTarget)):
		raise _not_set_up()
	return backend(settings=dict(setting), tenant=tenant_name())


def selected_target() -> BackupTarget:
	"""The reachable backup target inside the data region. Refuses every other case."""
	target = configured_target()
	if target is None:
		raise BackupTargetUnavailableError(_("This organization has selected no backup target."))
	data_region.require_region(target.settings["backend"], target.region)
	target.check()
	return target


def _backups_folder() -> str:
	return os.path.realpath(frappe.get_site_path("private", "backups"))


def copy_backup_files(paths: list[str]) -> list[str]:
	"""Copy backup files of this site to its backup target. Returns the keys that were written.

	Only files in the site's own `private/backups` folder are sent.
	"""
	folder = _backups_folder()
	files = []
	for path in paths:
		real = os.path.realpath(path)
		if os.path.dirname(real) != folder or not os.path.isfile(real):
			frappe.throw(_("Only backup files of this site can be sent."), exc=frappe.ValidationError)
		files.append(real)
	target = selected_target()
	keys = []
	for real in files:
		key = f"{target.tenant}/{os.path.basename(real)}"
		target.put(key, real)
		keys.append(key)
	return keys


def fetch_backup_files(keys: list[str]) -> list[str]:
	"""Copy backups of this site from its backup target into its backup folder for a restore (TEN-12).

	Every key must be one that `copy_backup_files` wrote for this site. A key of another site is
	refused before the target is reached. The files get their names only after every transfer ended, so
	a broken transfer leaves nothing behind and can run again. Returns the paths of the new files.
	"""
	frappe.only_for(RESTORE_ROLE)
	tenant = tenant_name()
	folder = _backups_folder()
	paths = {}
	for key in keys:
		owner, separator, name = key.partition("/") if isinstance(key, str) else ("", "", "")
		if owner != tenant or not separator or name in ("", ".", "..") or os.path.basename(name) != name:
			frappe.throw(_("Only backups of this site can be restored."), exc=frappe.PermissionError)
		paths[key] = os.path.join(folder, name)
	if any(os.path.lexists(path) for path in paths.values()):
		frappe.throw(_("A backup file with this name is already on this site."), exc=frappe.ValidationError)
	target = selected_target()
	with tempfile.TemporaryDirectory(prefix=".fetch-", dir=folder) as incoming:
		received = {}
		for key, path in paths.items():
			received[path] = os.path.join(incoming, os.path.basename(path))
			target.get(key, received[path])
		for path, incoming_path in received.items():
			# A link fails when the name exists. A file that came during the transfer is never replaced.
			os.link(incoming_path, path)
	return list(paths.values())
