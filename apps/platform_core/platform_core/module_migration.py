# SPDX-License-Identifier: MIT
"""CC-P744 (HYB-ISO04): try one module's data migration on a trial site and isolate a failure.

The bench host is a constructor argument (`MigrationTrialPort`). Tests pass an in-memory host;
the product passes the real trial bench client. This module never opens a production site, a
shell or a timer: an operator starts each trial by calling `ModuleMigrationTrial.run`.

Rules:

1. Only a trial site runs a trial. A production site is refused before any read or write.
2. Before the conversion, the run stores the module's inventory (record count per doctype,
   valid links and file checksums) and a backup of the module's data on that site.
3. A failed or interrupted conversion restores the backup and compares the inventory again.
   The outcome names every part that differs. An interruption is raised again after the restore.
4. Only a finished conversion is marked complete. A failed one never is, even when the restore
   does not bring every part back.
5. The run touches one module on one site. Other modules and other tenant sites keep working.
"""

from typing import Protocol

STATUS_DONE = "done"
STATUS_ROLLED_BACK = "rolled_back"
STATUS_RESTORE_MISMATCH = "restore_mismatch"
INVENTORY_PARTS = ("records", "links", "files")
MAX_NAME_LENGTH = 140


class MigrationTrialPort(Protocol):
	"""The trial bench operations a module migration trial needs."""

	def is_trial_site(self, site: str) -> bool: ...

	def installed_version(self, site: str, app: str) -> str: ...

	def inventory(self, site: str, app: str) -> dict: ...

	def backup(self, site: str, app: str) -> str: ...

	def migrate(self, site: str, app: str, version: str) -> None: ...

	def restore(self, site: str, app: str, backup_id: str) -> None: ...

	def mark_complete(self, site: str, app: str, version: str) -> None: ...


class ProductionSiteError(PermissionError):
	"""The site is not a trial site, so no migration trial may touch it."""


class ModuleMigrationTrial:
	def __init__(self, port: MigrationTrialPort):
		self._port = port

	def run(self, site: str, app: str, target_version: str) -> dict:
		site = _name(site, "site")
		app = _name(app, "app")
		target_version = _name(target_version, "target_version")
		if not self._port.is_trial_site(site):
			raise ProductionSiteError(f"{site} is not a trial site.")

		previous = self._port.installed_version(site, app)
		before = self._port.inventory(site, app)
		backup_id = self._port.backup(site, app)
		try:
			self._port.migrate(site, app, target_version)
		except BaseException as error:
			outcome = self._roll_back(site, app, backup_id, before, error)
			if isinstance(error, Exception):
				return outcome
			# An interruption must still stop the caller, after the data is back.
			error.migration_outcome = outcome
			raise

		self._port.mark_complete(site, app, target_version)
		return {
			"site": site,
			"app": app,
			"status": STATUS_DONE,
			"previous_version": previous,
			"version": target_version,
			"backup": backup_id,
		}

	def _roll_back(self, site, app, backup_id, before, error) -> dict:
		self._port.restore(site, app, backup_id)
		after = self._port.inventory(site, app)
		differences = [part for part in INVENTORY_PARTS if before.get(part) != after.get(part)]
		return {
			"site": site,
			"app": app,
			"status": STATUS_RESTORE_MISMATCH if differences else STATUS_ROLLED_BACK,
			"version": self._port.installed_version(site, app),
			"backup": backup_id,
			"error": type(error).__name__,
			"differences": differences,
		}


def _name(raw: object, field: str) -> str:
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > MAX_NAME_LENGTH:
		raise ValueError(f"{field} must be text of 1 to {MAX_NAME_LENGTH} characters.")
	return raw.strip()
