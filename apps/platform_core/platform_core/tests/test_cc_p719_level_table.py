# SPDX-License-Identifier: MIT
"""CC-P719 ninth review: one rule keeps the level of a tracked field in two upgrades in a row.

An upgrade does not lower the level in effect before it. The target is the highest of the level
before, the level after and a standard level the release raises; a lower live level gets one
permlevel Property Setter, and only a written level goes into the history.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import frappe

from platform_core.tests import test_cc_p719
from platform_core.tests.test_cc_p719 import ADMIN_USER, DOCTYPE, SITE_A, TrialBench, TrialTenantSite
from platform_core.tests.test_cc_p719_effective_level import _delete_stored, _effective_level, _last_upgrade
from platform_core.tests.test_cc_p719_levels import FIELD, RELEASE_FIELDS, _set_level, _setter, _tenant_field

TENANT_LEVEL = 2
# A release: (level of the standard field or None, level of a shipped permlevel setter, its source).
# (name, how the tenant sets its level (setter, field or setter and a label), first release, admin level between, second release, level after each
#  upgrade, permlevel records of each upgrade as (list, before, after)).
ROWS = [
	("custom fixture low", "setter", (None, 1, "fixture"), None, (None, 1, "fixture"), (2, 2),
		([("preserved", 1, 2)], [("preserved", 1, 2)])),
	("custom fixture equal", "setter", (None, 2, "fixture"), None, (None, 2, "fixture"), (2, 2), ([], [])),
	("custom fixture high", "setter", (None, 3, "fixture"), None, (None, 3, "fixture"), (3, 3), ([], [])),
	# `sync_customizations` skips the system generated setter of `set_field_level`.
	("custom custom json low, setter", "setter", (None, 1, "custom"), None, (None, 1, "custom"), (2, 2), ([], [])),
	("custom custom json low, field", "field", (None, 1, "custom"), None, (None, 1, "custom"), (2, 2),
		([("preserved", 1, 2)], [("preserved", 1, 2)])),
	# The release ships its level in every upgrade, so a level the admin lowers goes back to it.
	("custom fixture high, admin lowers", "setter", (None, 3, "fixture"), 1, (None, 3, "fixture"), (3, 3), ([], [])),
	# `CustomField.on_trash` deletes the setters of an adopted field: the standard level is in place.
	("adopted fixture low", "setter", (0, 1, "fixture"), None, (0, 1, "fixture"), (2, 2),
		([("preserved", 0, 2)], [("preserved", 1, 2)])),
	("adopted fixture equal", "setter", (0, 2, "fixture"), None, (0, 2, "fixture"), (2, 2), ([("preserved", 0, 2)], [])),
	("adopted fixture high", "setter", (0, 3, "fixture"), None, (0, 3, "fixture"), (3, 3), ([("app", 0, 3)], [])),
	("adopted custom json low", "setter", (0, None, None), None, (0, 1, "custom"), (2, 2),
		([("preserved", 0, 2)], [("preserved", 1, 2)])),
	("adopted with tenant label", "label", (0, None, None), None, (0, 1, "custom"), (2, 2),
		([("preserved", 0, 2)], [("preserved", 1, 2)])),
	("standard level 1 to 3", "setter", (1, None, None), None, (3, None, None), (2, 3),
		([("preserved", 1, 2)], [("app", 2, 3)])),
	# The release cannot lower the level it gave; the admin does.
	("standard level 3, admin lowers", "setter", (3, None, None), 1, (3, None, None), (3, 1), ([], [])),
]


def _ship(bench: TrialBench, version: str, release: tuple) -> None:
	"""Write one release: the standard field, a `custom/*.json` setter or a fixture file setter."""
	standard, level, source = release
	fields = list(RELEASE_FIELDS)
	if standard is not None:
		fields.append({**RELEASE_FIELDS[1], "fieldname": FIELD, "label": "Cost", "description": None, "permlevel": standard})
	setter = _setter("permlevel", str(level), "Int")
	bench.write_release(version, fields=fields, synced_property_setters=[setter] if source == "custom" else None)
	fixture_file = bench.app_root / "fixtures" / "property_setter.json"
	fixture_file.unlink(missing_ok=True)
	if source == "fixture":
		fixture_file.parent.mkdir(exist_ok=True)
		fixture_file.write_text(json.dumps([setter]), encoding="utf-8")


def _sync_fixtures(site: TrialTenantSite) -> None:
	"""`sync_fixtures` imports every fixture record again in each migration, before `after_migrate`."""
	post_schema = site._post_schema_from_bench
	fixture_file = site.bench.app_root / "fixtures" / "property_setter.json"

	def sync_fixtures_then_post_schema() -> None:
		for row in json.loads(fixture_file.read_text(encoding="utf-8")) if fixture_file.exists() else []:
			frappe.get_doc(dict(row)).insert(ignore_permissions=True)
		post_schema()

	site._post_schema_from_bench = sync_fixtures_then_post_schema


def _level_records(site: TrialTenantSite) -> list[tuple]:
	record = _last_upgrade(site)
	return [
		(name, row["before"], row["after"])
		for name, key in (("preserved", "preserved_properties"), ("app", "app_settings"))
		for row in record[key]
		if row["property"] == "permlevel"
	]


class TestLevelTable(unittest.TestCase):
	"""Every row runs two upgrades through Frappe's `SiteMigration.run` and the real hooks."""

	def setUp(self) -> None:
		stored_delete = patch.object(test_cc_p719._StoredDoc, "delete", _delete_stored, create=True)
		stored_delete.start()
		self.addCleanup(stored_delete.stop)

	def test_cc_p719_level_table_in_two_upgrades(self) -> None:
		for name, tenant, first, lowered, second, levels, records in ROWS:
			with self.subTest(row=name):
				bench = TrialBench(self)
				site = TrialTenantSite(SITE_A, bench)
				_sync_fixtures(site)
				with site.enter(ADMIN_USER):
					_tenant_field(site)
					if tenant == "field":
						next(iter(site.custom_fields.values()))["permlevel"] = TENANT_LEVEL
					else:
						_set_level(TENANT_LEVEL)
					if tenant == "label":
						frappe.get_doc(_setter("label", "Tenant Cost", "Data")).insert()
				found = []
				for version, release in (("1.1.0", first), ("1.2.0", second)):
					_ship(bench, version, release)
					site.run_migration()
					found.append((_effective_level(site), _level_records(site)))
					if lowered is not None and version == "1.1.0":
						with site.enter(ADMIN_USER):
							_set_level(lowered)
				self.assertEqual(found, [(levels[0], records[0]), (levels[1], records[1])])
				if tenant == "label":
					with site.enter(ADMIN_USER):
						self.assertEqual(frappe.get_meta(DOCTYPE).get_field(FIELD).label, "Tenant Cost")


if __name__ == "__main__":
	unittest.main()
