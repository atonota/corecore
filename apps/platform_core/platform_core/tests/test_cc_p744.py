# SPDX-License-Identifier: MIT
"""CC-P744 (HYB-ISO04): a faulty data migration of one module stays isolated.

The tests call `platform_core.module_migration.ModuleMigrationTrial`, the product entry point.
An in-memory host stands in for the trial bench: two tenant sites (`iso04-a`, `iso04-b`), each
with the trial app `iso04` and a second app `iso04_other`. No live site is created.

- Acceptance A: the trial conversion stops halfway. The return to the previous version keeps the
  relations, the files and the record counts. The second app and the other tenant keep working.
- Acceptance B: a production site is refused before any write. A failed migration is never
  marked complete, even when the restore does not bring the data back.
"""

import copy
import hashlib
import unittest

from platform_core.module_migration import (
	STATUS_DONE,
	STATUS_RESTORE_MISMATCH,
	STATUS_ROLLED_BACK,
	ModuleMigrationTrial,
	ProductionSiteError,
)

TRIAL_APP = "iso04"
OTHER_APP = "iso04_other"
SITE_A = "iso04-a.localhost"
SITE_B = "iso04-b.localhost"
PRODUCTION_SITE = "iso04-prod.example.test"
OLD = "1.0.0"
NEW = "2.0.0"


def _app_data(prefix: str) -> dict:
	return {
		"version": OLD,
		"records": {
			"Iso04 Customer": {f"{prefix}-C1": {}, f"{prefix}-C2": {}},
			"Iso04 Order": {
				f"{prefix}-O1": {"customer": f"{prefix}-C1", "attachment": f"/files/{prefix}-o1.pdf"},
				f"{prefix}-O2": {"customer": f"{prefix}-C2", "attachment": None},
			},
		},
		"files": {f"/files/{prefix}-o1.pdf": b"invented order scan"},
	}


class TrialBenchHost:
	"""In-memory trial bench. A conversion is a function that changes one app's data in place."""

	LINKS = {("Iso04 Order", "customer"): "Iso04 Customer"}

	def __init__(self, *, trial_sites=(SITE_A, SITE_B), lossy_restore=False):
		self.sites = {
			site: {app: _app_data(f"{site[:7]}-{app}") for app in (TRIAL_APP, OTHER_APP)}
			for site in (SITE_A, SITE_B, PRODUCTION_SITE)
		}
		self.trial_sites = set(trial_sites)
		self.lossy_restore = lossy_restore
		self.conversions = {}
		self.completed = []
		self.writes = []
		self.backups = {}

	def is_trial_site(self, site):
		return site in self.trial_sites

	def installed_version(self, site, app):
		return self.sites[site][app]["version"]

	def inventory(self, site, app):
		app_data = self.sites[site][app]
		links = sorted(
			(doctype, name, field, target)
			for doctype, rows in app_data["records"].items()
			for name, row in rows.items()
			for field, target in row.items()
			if (doctype, field) in self.LINKS and target in app_data["records"][self.LINKS[(doctype, field)]]
		)
		return {
			"records": {doctype: len(rows) for doctype, rows in app_data["records"].items()},
			"links": [list(link) for link in links],
			"files": {url: hashlib.sha256(body).hexdigest() for url, body in app_data["files"].items()},
		}

	def backup(self, site, app):
		backup_id = f"{site}/{app}/{len(self.backups) + 1}"
		self.backups[backup_id] = copy.deepcopy(self.sites[site][app])
		return backup_id

	def migrate(self, site, app, version):
		self.writes.append((site, app))
		self.conversions[app](self.sites[site][app])
		self.sites[site][app]["version"] = version

	def restore(self, site, app, backup_id):
		self.sites[site][app] = copy.deepcopy(self.backups[backup_id])
		if self.lossy_restore:
			self.sites[site][app]["files"].clear()

	def mark_complete(self, site, app, version):
		self.completed.append((site, app, version))


def _interrupted_conversion(app_data):
	"""Moves orders to a new doctype, drops a customer and a file, then stops halfway."""
	app_data["records"]["Iso04 Sales Order"] = app_data["records"].pop("Iso04 Order")
	app_data["records"]["Iso04 Customer"].popitem()
	app_data["files"].clear()
	raise KeyboardInterrupt("conversion stopped halfway")


def _faulty_conversion(app_data):
	app_data["files"].clear()
	raise ValueError("bad row")


def _safe_conversion(app_data):
	for row in app_data["records"]["Iso04 Order"].values():
		row["status"] = "Open"


class ModuleMigrationTrialTest(unittest.TestCase):
	def test_interrupted_conversion_keeps_relations_files_and_counts_and_others_keep_working(self):
		host = TrialBenchHost()
		host.conversions = {TRIAL_APP: _interrupted_conversion, OTHER_APP: _safe_conversion}
		before = host.inventory(SITE_A, TRIAL_APP)
		self.assertEqual(len(before["links"]), 2)

		with self.assertRaises(KeyboardInterrupt) as stopped:
			ModuleMigrationTrial(host).run(SITE_A, TRIAL_APP, NEW)

		outcome = stopped.exception.migration_outcome
		self.assertEqual(outcome["status"], STATUS_ROLLED_BACK)
		self.assertEqual(outcome["version"], OLD)
		self.assertEqual(outcome["differences"], [])
		self.assertEqual(host.inventory(SITE_A, TRIAL_APP), before)
		self.assertEqual(host.installed_version(SITE_A, TRIAL_APP), OLD)
		self.assertEqual(host.completed, [])

		other_app = ModuleMigrationTrial(host).run(SITE_A, OTHER_APP, NEW)
		host.conversions[TRIAL_APP] = _safe_conversion
		other_tenant = ModuleMigrationTrial(host).run(SITE_B, TRIAL_APP, NEW)
		self.assertEqual(other_app["status"], STATUS_DONE)
		self.assertEqual(other_tenant["status"], STATUS_DONE)
		self.assertEqual(host.completed, [(SITE_A, OTHER_APP, NEW), (SITE_B, TRIAL_APP, NEW)])

	def test_production_is_refused_and_a_failed_migration_is_never_marked_complete(self):
		host = TrialBenchHost(lossy_restore=True)
		host.conversions = {TRIAL_APP: _interrupted_conversion}
		production_before = copy.deepcopy(host.sites[PRODUCTION_SITE])

		with self.assertRaises(ProductionSiteError):
			ModuleMigrationTrial(host).run(PRODUCTION_SITE, TRIAL_APP, NEW)
		self.assertEqual(host.sites[PRODUCTION_SITE], production_before)
		self.assertEqual((host.writes, host.backups), ([], {}))

		host.conversions[TRIAL_APP] = _faulty_conversion
		outcome = ModuleMigrationTrial(host).run(SITE_A, TRIAL_APP, NEW)
		self.assertEqual(outcome["status"], STATUS_RESTORE_MISMATCH)
		self.assertEqual(outcome["error"], "ValueError")
		self.assertEqual(outcome["differences"], ["files"])
		self.assertEqual(host.completed, [])


if __name__ == "__main__":
	unittest.main()
