# SPDX-License-Identifier: MIT
"""CC-P719 review findings: compare effective fields, keep the snapshot, keep adopted settings.

1. An old option setter is part of the field before and after the upgrade. It is no conflict.
2. The snapshot outlives an interrupted migration. A rerun reuses it and success deletes it.
3. A standard field that adopts a tenant field keeps the tenant's settings and reports them.
4. A removed type or field is reported. An app setter that narrows options or length conflicts.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from platform_core.access import tenant_customizations
from platform_core.site_upgrade import GROUP_DONE, GROUP_FAILED, StagedSiteUpgrade
from platform_core.tests.test_cc_p719 import (
	ADMIN_USER,
	DOCTYPE,
	SITE_A,
	SITE_B,
	TRIAL_APP,
	FakeCustomizationUpgradePort,
	TrialBench,
	TrialClusterSiteProvider,
	TrialTenantSite,
	_docfield,
)

OPTIONS = "Normal\nHigh"
WIDE_OPTIONS = "Normal\nHigh\nUrgent"
Guard = tenant_customizations.CustomizationUpgradeGuard


def _label(fieldname: str, label: str) -> dict:
	return {"doctype": DOCTYPE, "fieldname": fieldname, "property": "label", "value": label}


def _priority(options: str = OPTIONS) -> dict:
	return {"fieldname": "priority", "fieldtype": "Select", "options": options, "length": 0, "is_custom_field": 0}


def _shipped(fieldname: str, fieldtype: str = "Select", **spec) -> dict:
	return {"app": TRIAL_APP, "source": "doctype", "dt": DOCTYPE, "fieldname": fieldname, "fieldtype": fieldtype, **spec}


def _release(bench: TrialBench, version: str, setters: list[dict] | None = None) -> None:
	fields = [_docfield("title", "Data", reqd=1), _docfield("priority", "Select", options=OPTIONS)]
	bench.write_release(version, fields=fields, synced_property_setters=setters)


def _setter(prop: str, setting: str, property_type: str = "Text") -> dict:
	return {
		"doctype": "Property Setter", "doctype_or_field": "DocField", "doc_type": DOCTYPE, "field_name": "priority",
		"property": prop, "property_type": property_type, "value": setting, "is_system_generated": 0,
	}


class TestEffectiveFieldComparison(unittest.TestCase):
	"""Finding 1 and 4: compare the effective field before and after the upgrade."""

	def setUp(self) -> None:
		patcher = patch("frappe.translate.get_all_translations", return_value={})
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_cc_p719_remaining_option_setter_is_no_false_conflict(self) -> None:
		"""Meta holds an old setter's option; the same setter stays after the upgrade."""
		port = FakeCustomizationUpgradePort(
			SITE_A,
			properties=[_label("priority", "Urgency")],
			existing_fields={(DOCTYPE, "priority"): _priority(WIDE_OPTIONS)},
			incoming=[_shipped("priority", options=OPTIONS)],
		)
		port.live_setters[(DOCTYPE, "priority")] = {"options": WIDE_OPTIONS}
		self.assertEqual(Guard(port).inspect()["conflicts"], [])
		Guard(port).before_migrate()

		port.live_setters.clear()
		self.assertEqual([row["fieldname"] for row in Guard(port).inspect()["conflicts"]], ["priority"])

	def test_cc_p719_app_setter_narrowing_options_or_length_conflicts(self) -> None:
		"""An incoming options or length setter that drops stored values stops the upgrade."""
		reference = {"fieldname": "reference", "fieldtype": "Data", "options": None, "length": 140}
		port = FakeCustomizationUpgradePort(
			SITE_A,
			properties=[_label("priority", "Urgency"), _label("reference", "Ref")],
			existing_fields={(DOCTYPE, "priority"): _priority(), (DOCTYPE, "reference"): reference},
			incoming=[
				{"app": TRIAL_APP, "source": "property_setter", "dt": DOCTYPE, "fieldname": "priority",
				 "fieldtype": None, "setter": {"options": "Normal"}},
				{"app": TRIAL_APP, "source": "fixture", "dt": DOCTYPE, "fieldname": "reference",
				 "fieldtype": None, "setter": {"length": 20}},
			],
		)
		conflicts = Guard(port).inspect()["conflicts"]
		self.assertEqual(sorted(row["fieldname"] for row in conflicts), ["priority", "reference"])
		with self.assertRaises(tenant_customizations.CustomizationUpgradeConflictError):
			Guard(port).before_migrate()

	def test_cc_p719_removed_doctype_and_field_are_reported(self) -> None:
		"""A tenant setting on a removed field and a tenant field on a removed type are named."""
		port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[{"dt": "Gone Order", "fieldname": "custom_note", "fieldtype": "Data", "label": "Note"}],
			properties=[_label("reference", "Ref"), _label("vanished", "Gone")],
			existing_fields={(DOCTYPE, "reference"): {"fieldname": "reference", "fieldtype": "Data", "is_custom_field": 0}},
			incoming=[_shipped("title", "Data")],
		)
		port.standard_doctypes = {DOCTYPE, "Gone Order"}
		missing = [(row["reason"], row["doctype"], row["fieldname"]) for row in Guard(port).inspect()["missing_targets"]]
		self.assertEqual(
			missing,
			[("doctype_removed", "Gone Order", None), ("field_removed", DOCTYPE, "reference"), ("field_missing", DOCTYPE, "vanished")],
		)
		self.assertEqual(len(Guard(port).before_migrate()["missing_targets"]), 3)

	def test_cc_p719_site_upgrade_with_old_option_setter_and_narrowing_app_setter(self) -> None:
		"""Real migrate: an unchanged release passes; an app setter narrowing options fails on site A only."""
		bench = TrialBench(self)
		_release(bench, "1.1.0")
		site_a, site_b = TrialTenantSite(SITE_A, bench), TrialTenantSite(SITE_B, bench)
		provider = TrialClusterSiteProvider({SITE_A: site_a, SITE_B: site_b})
		with site_a.enter(ADMIN_USER):
			frappe.get_doc(_setter("options", WIDE_OPTIONS)).insert()
			frappe.get_doc(_setter("label", "Urgency", "Data")).insert()

		_release(bench, "1.2.0")
		done = StagedSiteUpgrade(provider, "custom01-120", "1.2.0", [SITE_A, SITE_B], group_size=2).run_next_group()
		self.assertEqual(done["status"], GROUP_DONE)
		with site_a.enter(ADMIN_USER):
			priority = frappe.get_meta(DOCTYPE).get_field("priority")
			self.assertEqual((priority.options, priority.label), (WIDE_OPTIONS, "Urgency"))

		narrowing = {key: entry for key, entry in _setter("options", "Normal").items() if key != "doctype"}
		_release(bench, "1.3.0", setters=[narrowing])
		before_b = site_b.snapshot_state()
		failed = StagedSiteUpgrade(provider, "custom01-130", "1.3.0", [SITE_A, SITE_B], group_size=2).run_next_group()
		self.assertEqual(failed["status"], GROUP_FAILED)
		self.assertEqual(site_b.snapshot_state(), before_b)


class TestPersistentSnapshot(unittest.TestCase):
	"""Finding 2: the snapshot is stored per site before changes and deleted only after success."""

	def setUp(self) -> None:
		patcher = patch("frappe.translate.get_all_translations", return_value={})
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_cc_p719_interrupted_migration_reuses_snapshot(self) -> None:
		"""A rerun keeps the first snapshot; a failed restore keeps it; a successful restore deletes it."""
		field = {"dt": DOCTYPE, "fieldname": "custom_note", "fieldtype": "Data", "label": "Tenant Note"}
		app_write = {"app": TRIAL_APP, "source": "custom", "dt": DOCTYPE, "fieldname": "custom_note",
			"fieldtype": "Data", "label": "App Overwrite"}
		port = FakeCustomizationUpgradePort(SITE_A, fields=[field], incoming=[app_write])
		Guard(port).before_migrate()
		port.stored_fields[0]["label"] = "App Overwrite"
		Guard(port).before_migrate()
		self.assertEqual(port.load_snapshot()["fields"][0]["label"], "Tenant Note")

		with patch.object(port, "ensure_tenant_custom_field", side_effect=RuntimeError("interrupted")):
			with self.assertRaises(RuntimeError):
				Guard(port).after_migrate()
		self.assertIsNotNone(port.load_snapshot())

		self.assertEqual(Guard(port).after_migrate()["restored_fields"], 1)
		self.assertEqual(port.stored_fields[0]["label"], "Tenant Note")
		self.assertIsNone(port.load_snapshot())

	def test_cc_p719_site_snapshot_survives_a_new_process_per_site(self) -> None:
		"""The adapter keeps the snapshot outside `frappe.local` and apart for each site."""
		bench = TrialBench(self)
		site_a, site_b = TrialTenantSite(SITE_A, bench), TrialTenantSite(SITE_B, bench)
		with site_a.enter(ADMIN_USER):
			tenant_customizations.SiteCustomizationSource().save_snapshot({"site": SITE_A, "fields": [], "properties": []})
		with site_b.enter(ADMIN_USER):
			self.assertIsNone(tenant_customizations.SiteCustomizationSource().load_snapshot())
		with site_a.enter(ADMIN_USER):
			source = tenant_customizations.SiteCustomizationSource()
			self.assertEqual(source.load_snapshot()["site"], SITE_A)
			source.clear_snapshot()
			frappe.db.rollback()
			self.assertIsNotNone(source.load_snapshot())
			source.clear_snapshot()
			frappe.db.commit()
			self.assertIsNone(source.load_snapshot())


class TestAdoptedFieldSettings(unittest.TestCase):
	"""Finding 3: a standard field with the same name keeps the tenant's own settings."""

	def setUp(self) -> None:
		patcher = patch("frappe.translate.get_all_translations", return_value={})
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_cc_p719_adopted_field_keeps_tenant_settings_and_reports_them(self) -> None:
		"""reqd, default, read_only, unique and description stay; before and after are recorded."""
		tenant = {"reqd": 1, "default": "A-1", "read_only": 1, "unique": 1, "description": "Tenant note."}
		field = {"dt": DOCTYPE, "fieldname": "custom_code", "fieldtype": "Data", "label": "Code", **tenant}
		shipped = _shipped("custom_code", "Data", label="Code", reqd=0, default=None, read_only=0, unique=0,
			description="App code.")
		port = FakeCustomizationUpgradePort(SITE_A, fields=[field], incoming=[shipped],
			adopted_standard_fields={(DOCTYPE, "custom_code")})
		Guard(port).before_migrate()
		restore_summary = Guard(port).after_migrate()

		stored = {row["property"]: row["value"] for row in port.stored_properties}
		self.assertEqual(stored, {"reqd": "1", "default": "A-1", "read_only": "1", "unique": "1", "description": "Tenant note."})
		changes = {row["property"]: (row["before"], row["after"]) for row in restore_summary["preserved_properties"]}
		self.assertEqual(changes["description"], ("App code.", "Tenant note."))
		self.assertEqual(changes["reqd"], (0, 1))

	def test_cc_p719_site_adapter_writes_adopted_setting(self) -> None:
		"""The site adapter writes a description setter on a standard field."""
		bench = TrialBench(self)
		site_a = TrialTenantSite(SITE_A, bench)
		with site_a.enter(ADMIN_USER):
			row = {"doctype": DOCTYPE, "fieldname": "title", "property": "description", "value": "Tenant title."}
			self.assertTrue(tenant_customizations.SiteCustomizationSource().ensure_tenant_property(row))
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field("title").description, "Tenant title.")


if __name__ == "__main__":
	unittest.main()
