# SPDX-License-Identifier: MIT
"""CC-P719 fifth review: an interrupted upgrade loses no tenant row, value or permission level.

1. A release file can write a tenant field or setting with `is_system_generated` on. A rerun
   after a crash before `after_migrate` does not count that row as deleted.
2. A fixture record is deleted and inserted again, so a key the record lacks is the release's
   empty value, not the tenant's.
3. The `permlevel` of a tenant field survives the snapshot, the restore and the adoption.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from platform_core.access import api as access_api
from platform_core.access import tenant_customizations
from platform_core.tests.test_cc_p719 import (
	ADMIN_USER,
	CUSTOM_FIELD_NAME,
	DOCTYPE,
	SITE_A,
	TRIAL_APP,
	FakeCustomizationUpgradePort,
	TrialBench,
	TrialTenantSite,
	_docfield,
)

Guard = tenant_customizations.CustomizationUpgradeGuard
RELEASE_FIELDS = [
	_docfield("title", "Data", label="Title", reqd=1),
	_docfield("reference", "Data", label="Reference"),
]


def _field(fieldname: str, **spec) -> dict:
	return {"dt": DOCTYPE, "fieldname": fieldname, "fieldtype": "Data", **spec}


def _custom_field(site: TrialTenantSite) -> dict:
	return next(row for row in site.custom_fields.values() if row["fieldname"] == CUSTOM_FIELD_NAME)


def _setters(site: TrialTenantSite) -> dict:
	return {
		row["property"]: (row["value"], row.get("is_system_generated"))
		for row in site.property_setters.values()
		if row.get("field_name") == "reference"
	}


class TestFlaggedReleaseWriteCrash(unittest.TestCase):
	"""Finding 1 on the site: Frappe's real sync of `custom/*.json` flags the tenant rows."""

	def test_cc_p719_crash_after_flagged_release_write_keeps_tenant_field_label_and_hidden(self) -> None:
		bench = TrialBench(self)
		site = TrialTenantSite(SITE_A, bench)
		with site.enter(ADMIN_USER):
			frappe.get_doc(
				{
					"doctype": "Custom Field",
					"dt": DOCTYPE,
					"fieldname": CUSTOM_FIELD_NAME,
					"label": "Gate Note",
					"fieldtype": "Data",
				}
			).insert()
			access_api.set_field_property(DOCTYPE, "reference", "label", "Customer Order Number")
			access_api.set_field_property(DOCTYPE, "reference", "hidden", "1")
		flagged = {
			"doctype_or_field": "DocField",
			"doc_type": DOCTYPE,
			"field_name": "reference",
			"is_system_generated": 1,
		}
		bench.write_release(
			"1.1.0",
			fields=RELEASE_FIELDS,
			synced_custom_fields=[_field(CUSTOM_FIELD_NAME, label="App Note", is_system_generated=1)],
			synced_property_setters=[
				{**flagged, "property": "label", "value": "App Reference", "property_type": "Data"},
				{**flagged, "property": "hidden", "value": "0", "property_type": "Check"},
			],
		)
		crash = RuntimeError("worker stopped before after_migrate")
		with patch.object(tenant_customizations, "restore_upgrade_customizations", side_effect=crash):
			with self.assertRaises(RuntimeError):
				site.run_migration()
		self.assertEqual(
			(_custom_field(site)["label"], _custom_field(site)["is_system_generated"]), ("App Note", 1)
		)
		self.assertEqual(_setters(site), {"label": ("App Reference", 1), "hidden": ("0", 1)})

		site.run_migration()
		self.assertEqual(
			(_custom_field(site)["label"], _custom_field(site)["is_system_generated"]), ("Gate Note", 0)
		)
		self.assertEqual(_setters(site), {"label": ("Customer Order Number", 0), "hidden": ("1", 0)})
		with site.enter(ADMIN_USER):
			self.assertIsNone(tenant_customizations.SiteCustomizationSource().load_snapshot())


class TestFixtureReinsert(unittest.TestCase):
	"""Finding 2: a key a fixture record lacks becomes empty, and the empty value is the release's."""

	def _rerun(self, source: str) -> dict:
		port = FakeCustomizationUpgradePort(
			SITE_A, fields=[_field("custom_note", label="App", description=None)]
		)
		port.snapshots[SITE_A] = {
			"site": SITE_A,
			"fields": [_field("custom_note", label="Tenant", description="Tenant note.")],
			"properties": [],
			"app_writes": [{"app": TRIAL_APP, "source": source, **_field("custom_note", label="App")}],
		}
		Guard(port).before_migrate()
		Guard(port).after_migrate()
		return port.tenant_fields()[0]

	def test_cc_p719_fixture_reinsert_empty_key_is_the_release_write(self) -> None:
		restored = self._rerun("fixture")
		self.assertEqual((restored["label"], restored["description"]), ("Tenant", "Tenant note."))

	def test_cc_p719_custom_file_update_keeps_a_value_the_tenant_cleared(self) -> None:
		restored = self._rerun("custom_fields")
		self.assertEqual((restored["label"], restored["description"]), ("Tenant", None))


class TestPermlevelKept(unittest.TestCase):
	"""Finding 3: the permission level of a tenant field never falls to 0."""

	def test_cc_p719_adopted_field_keeps_tenant_permlevel_and_records_it(self) -> None:
		port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[_field("custom_cost", label="Cost", permlevel=1)],
			incoming=[{"app": TRIAL_APP, "source": "doctype", **_field("custom_cost", label="Cost")}],
			adopted_standard_fields={(DOCTYPE, "custom_cost")},
		)
		Guard(port).before_migrate()
		summary = Guard(port).after_migrate()
		self.assertEqual(summary["promoted_fields"], 1)
		self.assertIn(
			{"doctype": DOCTYPE, "fieldname": "custom_cost", "property": "permlevel", "value": "1"},
			port.stored_properties,
		)
		kept = {(row["property"], row["after"]) for row in port.history[-1]["preserved_properties"]}
		self.assertIn(("permlevel", 1), kept)

	def test_cc_p719_site_snapshot_and_restore_keep_permlevel(self) -> None:
		site = TrialTenantSite(SITE_A, TrialBench(self))
		with site.enter(ADMIN_USER):
			source = tenant_customizations.SiteCustomizationSource()
			frappe.get_doc(
				{"doctype": "Custom Field", **_field(CUSTOM_FIELD_NAME, label="Cost"), "permlevel": 1}
			).insert()
			row = source.tenant_fields()[0]
			self.assertEqual(row["permlevel"], 1)
			_custom_field(site)["permlevel"] = 0
			self.assertTrue(source.ensure_tenant_custom_field(row))
			self.assertEqual(_custom_field(site)["permlevel"], 1)
			frappe.delete_doc("Custom Field", _custom_field(site)["name"], force=True)
			self.assertTrue(source.ensure_tenant_custom_field(row))
			self.assertEqual(_custom_field(site)["permlevel"], 1)


if __name__ == "__main__":
	unittest.main()
