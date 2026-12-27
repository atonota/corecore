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

Frappe writes the backup files under the site's own `private/backups` folder. This module does not
make backups and runs no scheduled job. The caller hands it the files to copy.
"""

from __future__ import annotations

import os

import frappe
from frappe import _

from platform_core import data_region
from platform_core.file_storage import tenant_name

SETTING = "backup_target"
HOOK = "backup_target_backends"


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


def copy_backup_files(paths: list[str]) -> list[str]:
	"""Copy backup files of this site to its backup target. Returns the keys that were written.

	Only files in the site's own `private/backups` folder are sent.
	"""
	folder = os.path.realpath(frappe.get_site_path("private", "backups"))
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
