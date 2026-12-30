# SPDX-License-Identifier: MIT
"""CC-P719 seventh review: one rule decides the effective level and the tenant's own settings.

1. A release that raises the level of a tenant field raises a lower permlevel Property Setter too.
2. Only the settings of the snapshot count as the tenant's: a setter the release syncs does not hide
   the label of the tenant's Custom Field.
3. A hidden setting that is already in place is not recorded as dropped.

Eighth review: a fixture or a `custom/*.json` record of the release ships a lower level of the field.
4. The level of `level_setting` is written over the fixture lock, in two upgrades in a row.
5. A field the standard DocField adopted keeps its level in the next upgrade too.
6. The history records the level `level_setting` keeps, not the level the release brings.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import frappe

from platform_core.access import tenant_customizations
from platform_core.tests import test_cc_p719
from platform_core.tests.test_cc_p719 import ADMIN_USER, DOCTYPE, SITE_A, TrialBench, TrialTenantSite
from platform_core.tests.test_cc_p719_levels import FIELD, RELEASE_FIELDS, _set_level, _setter, _tenant_field

TENANT_LEVEL = 2
LOWERED_LEVEL = 1
# How the release brings the level: (name, level of the shipped field, level of a shipped Property Setter).
RELEASES = [("lower", 1, None), ("equal", 2, None), ("higher", 3, None), ("new setter", None, 1)]
SHIPPED_LEVEL = 1
# (tenant level, level the admin sets between both upgrades or None, level after each upgrade).
TWO_UPGRADES = [(2, None, (2, 2)), (3, 2, (3, 2)), (3, 0, (3, SHIPPED_LEVEL))]


def _release(bench: TrialBench, site: TrialTenantSite, field_level: int | None, setter_level: int | None, adopt: bool) -> None:
	"""Ship the field as a standard DocField (`adopt`) or as a synced Custom Field of the release.

	A shipped Property Setter is written after the schema sync and before `after_migrate`, as
	`sync_fixtures` does in `SiteMigration.post_schema_updates`.
	"""
	level = {} if field_level is None else {"permlevel": field_level}
	if adopt:
		standard = {**RELEASE_FIELDS[1], "fieldname": FIELD, "label": "Cost", "description": None, **level}
		bench.write_release("1.1.0", fields=[*RELEASE_FIELDS, standard])
	else:
		synced = {"dt": DOCTYPE, "fieldname": FIELD, "fieldtype": "Data", "label": "Cost", **level}
		bench.write_release("1.1.0", fields=RELEASE_FIELDS, synced_custom_fields=[synced])
	if setter_level is not None:
		_release_setter(site, _setter("permlevel", str(setter_level), "Int"))


def _release_setter(site: TrialTenantSite, setter: dict) -> None:
	post_schema = site._post_schema_from_bench

	def sync_fixture_then_post_schema() -> None:
		frappe.get_doc({**setter, "is_system_generated": 0}).insert(ignore_permissions=True)
		post_schema()

	site._post_schema_from_bench = sync_fixture_then_post_schema


def _ship_level(bench: TrialBench, site: TrialTenantSite, source: str, adopt: bool, second: bool) -> None:
	"""Ship the level in a real fixture file or in a real `custom/*.json` record of the release.

	`sync_fixtures` imports every record of the fixture file again in each migration. Frappe's
	field check refuses a `custom/*.json` sync while the adopted Custom Field is still there, so
	the record of an adopted field comes with the second release.
	"""
	setter = _setter("permlevel", str(SHIPPED_LEVEL), "Int")
	fields = [*RELEASE_FIELDS, {**RELEASE_FIELDS[1], "fieldname": FIELD, "label": "Cost"}] if adopt else RELEASE_FIELDS
	custom = source == "custom" and (second or not adopt)
	bench.write_release("1.2.0" if second else "1.1.0", fields=fields, synced_property_setters=[setter] if custom else None)
	if source != "fixture" or second:
		return
	fixture_file = bench.app_root / "fixtures" / "property_setter.json"
	fixture_file.parent.mkdir(exist_ok=True)
	fixture_file.write_text(json.dumps([setter]), encoding="utf-8")
	post_schema = site._post_schema_from_bench

	def sync_fixtures_then_post_schema() -> None:
		for row in json.loads(fixture_file.read_text(encoding="utf-8")):
			frappe.get_doc(dict(row)).insert(ignore_permissions=True)
		post_schema()

	site._post_schema_from_bench = sync_fixtures_then_post_schema


def _delete_stored(doc, ignore_permissions: bool = False, force: bool = False) -> None:
	"""`Document.delete` of the in-memory site, which `delete_property_setter` calls."""
	doc._site._delete_doc(doc.doctype, doc.name, ignore_permissions=ignore_permissions, force=force)


def _effective_level(site: TrialTenantSite) -> int:
	with site.enter(ADMIN_USER):
		return frappe.get_meta(DOCTYPE).get_field(FIELD).permlevel


def _last_upgrade(site: TrialTenantSite) -> dict:
	with site.enter(ADMIN_USER):
		return tenant_customizations.SiteCustomizationSource().upgrade_history()[-1]


class TestEffectiveLevelTable(unittest.TestCase):
	"""Findings 1 and 2: the highest level wins once; a level the admin lowers later stays."""

	def setUp(self) -> None:
		stored_delete = patch.object(test_cc_p719._StoredDoc, "delete", _delete_stored, create=True)
		stored_delete.start()
		self.addCleanup(stored_delete.stop)

	def test_cc_p719_effective_level_is_the_highest_and_a_later_lowering_stays(self) -> None:
		for in_setter in (False, True):
			for name, field_level, setter_level in RELEASES:
				for adopt in (True, False):
					with self.subTest(in_setter=in_setter, release=name, adopt=adopt):
						bench = TrialBench(self)
						site = TrialTenantSite(SITE_A, bench)
						with site.enter(ADMIN_USER):
							_tenant_field(site)
							if in_setter:
								_set_level(TENANT_LEVEL)
							else:
								row = next(iter(site.custom_fields.values()))
								row["permlevel"] = TENANT_LEVEL
						_release(bench, site, field_level, setter_level, adopt)
						site.run_migration()
						expected = max(TENANT_LEVEL, field_level or 0, setter_level or 0)
						self.assertEqual(_effective_level(site), expected)
						with site.enter(ADMIN_USER):
							_set_level(LOWERED_LEVEL)
						site.run_migration()
						self.assertEqual(_effective_level(site), LOWERED_LEVEL)


class TestShippedLevelInTwoUpgrades(unittest.TestCase):
	"""Findings 4 and 5: the higher of the tenant's and the shipped level wins in every upgrade."""

	def setUp(self) -> None:
		stored_delete = patch.object(test_cc_p719._StoredDoc, "delete", _delete_stored, create=True)
		stored_delete.start()
		self.addCleanup(stored_delete.stop)

	def test_cc_p719_shipped_level_does_not_lower_the_tenant_level_in_two_upgrades(self) -> None:
		for source in ("fixture", "custom"):
			for adopt in (False, True):
				for tenant_level, lowered, expected in TWO_UPGRADES:
					with self.subTest(source=source, adopt=adopt, tenant=tenant_level, lowered=lowered):
						bench = TrialBench(self)
						site = TrialTenantSite(SITE_A, bench)
						with site.enter(ADMIN_USER):
							_tenant_field(site)
							_set_level(tenant_level)
						_ship_level(bench, site, source, adopt, second=False)
						site.run_migration()
						first = _effective_level(site)
						if lowered is not None:
							with site.enter(ADMIN_USER):
								_set_level(lowered)
						_ship_level(bench, site, source, adopt, second=True)
						site.run_migration()
						self.assertEqual((first, _effective_level(site)), expected)

	def test_cc_p719_history_records_the_level_of_level_setting(self) -> None:
		bench = TrialBench(self)
		site = TrialTenantSite(SITE_A, bench)
		with site.enter(ADMIN_USER):
			_tenant_field(site)
			_set_level(2)
		_adopting_release_with_level(bench, SHIPPED_LEVEL)
		site.run_migration()
		self.assertEqual(_effective_level(site), 2)
		record = _last_upgrade(site)
		levels = [(row["before"], row["after"]) for row in record["app_settings"] if row["property"] == "permlevel"]
		self.assertEqual(levels, [])
		kept = [(row["before"], row["after"]) for row in record["preserved_properties"] if row["property"] == "permlevel"]
		self.assertEqual(kept, [(SHIPPED_LEVEL, 2)])


def _adopting_release_with_level(bench: TrialBench, level: int) -> None:
	standard = {**RELEASE_FIELDS[1], "fieldname": FIELD, "label": "Cost", "permlevel": level}
	bench.write_release("1.1.0", fields=[*RELEASE_FIELDS, standard])


class TestSnapshotOwnsTenantSettings(unittest.TestCase):
	"""Finding 2: a Property Setter the release syncs is not the tenant's setting."""

	def test_cc_p719_release_label_setter_does_not_replace_tenant_label_of_adopted_field(self) -> None:
		bench = TrialBench(self)
		site = TrialTenantSite(SITE_A, bench)
		with site.enter(ADMIN_USER):
			frappe.get_doc(
				{"doctype": "Custom Field", "dt": DOCTYPE, "fieldname": FIELD, "label": "Tenant Cost", "fieldtype": "Data"}
			).insert()
		bench.write_release(
			"1.1.0",
			fields=[*RELEASE_FIELDS, {**RELEASE_FIELDS[1], "fieldname": FIELD, "label": "Cost", "description": None}],
		)
		_release_setter(site, _setter("label", "Release Cost", "Data"))
		site.run_migration()
		with site.enter(ADMIN_USER):
			adopted = frappe.get_meta(DOCTYPE).get_field(FIELD)
			self.assertEqual((adopted.is_custom_field, adopted.label), (0, "Tenant Cost"))
		kept = [(row["property"], row["before"], row["after"]) for row in _last_upgrade(site)["preserved_properties"]]
		self.assertIn(("label", "Release Cost", "Tenant Cost"), kept)


class TestSettingInPlace(unittest.TestCase):
	"""Finding 4: the check for a setting in place comes before the hidden level check."""

	def test_cc_p719_hidden_setting_in_place_is_not_recorded_as_dropped(self) -> None:
		bench = TrialBench(self)
		site = TrialTenantSite(SITE_A, bench)
		with site.enter(ADMIN_USER):
			_tenant_field(site)
			frappe.get_doc(_setter("hidden", "1", "Check")).insert()
			_set_level(1)
		site.run_migration()
		self.assertEqual(_last_upgrade(site)["dropped_properties"], [])
		self.assertEqual(_effective_level(site), 1)


if __name__ == "__main__":
	unittest.main()
