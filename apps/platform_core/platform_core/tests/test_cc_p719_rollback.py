# SPDX-License-Identifier: MIT
"""CC-P719 second review: a rolled back site, a lasting upgrade record and the effective field.

1. An unfinished snapshot carries its target versions and start time. A rerun after a return to
   an older release keeps the tenant's later changes and undoes only what the release wrote.
2. Every finished upgrade is recorded with the before and after values and the new app settings.
3. Adoption compares the snapshot field with the effective standard field.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from platform_core.access import tenant_customizations
from platform_core.site_upgrade import GROUP_DONE, StagedSiteUpgrade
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

Guard = tenant_customizations.CustomizationUpgradeGuard


def _field(fieldname: str, label: str, fieldtype: str = "Data", **spec) -> dict:
	return {"dt": DOCTYPE, "fieldname": fieldname, "fieldtype": fieldtype, "label": label, **spec}


def _shipped(fieldname: str, fieldtype: str = "Data", source: str = "doctype", **spec) -> dict:
	return {
		"app": TRIAL_APP,
		"source": source,
		"dt": DOCTYPE,
		"fieldname": fieldname,
		"fieldtype": fieldtype,
		**spec,
	}


def _labels(rows: list[dict]) -> dict[str, str]:
	return {row["fieldname"]: row["label"] for row in rows}


class TestRolledBackSnapshot(unittest.TestCase):
	"""Finding 1: an unfinished snapshot no longer always wins."""

	def _interrupted(self, fields: list[dict], incoming: list[dict]) -> FakeCustomizationUpgradePort:
		port = FakeCustomizationUpgradePort(SITE_A, fields=fields, incoming=incoming)
		port.target_versions = {TRIAL_APP: "1.1.0"}
		Guard(port).before_migrate()
		stored = port.load_snapshot()
		self.assertEqual(stored["target_versions"], {TRIAL_APP: "1.1.0"})
		self.assertTrue(stored["started_at"])
		return port

	def test_cc_p719_rollback_keeps_later_tenant_changes_and_undoes_app_writes(self) -> None:
		"""Release 1.1 overwrote a label and stopped; after a return to 1.0 the tenant edited fields."""
		port = self._interrupted(
			[_field("custom_note", "Tenant Note"), _field("custom_other", "Other")],
			[_shipped("custom_note", source="custom", label="App Label")],
		)
		port.stored_fields[0]["label"] = "App Label"
		port.target_versions, port.incoming = {TRIAL_APP: "1.0.0"}, []
		port.stored_fields[1]["label"] = "Later"
		port.stored_fields.append(_field("custom_extra", "Extra"))

		inspection = Guard(port).before_migrate()
		self.assertTrue(inspection["snapshot"]["rolled_back"])
		self.assertIn(
			("custom_other", "label"),
			{(row["fieldname"], row["setting"]) for row in inspection["snapshot"]["reconciled"]},
		)
		self.assertEqual(
			_labels(port.load_snapshot()["fields"]),
			{"custom_note": "Tenant Note", "custom_other": "Later", "custom_extra": "Extra"},
		)
		Guard(port).after_migrate()
		self.assertEqual(
			_labels(port.stored_fields),
			{"custom_note": "Tenant Note", "custom_other": "Later", "custom_extra": "Extra"},
		)
		self.assertIsNone(port.load_snapshot())
		self.assertEqual(port.history[-1]["target_versions"], {TRIAL_APP: "1.0.0"})

	def test_cc_p719_rollback_change_lifts_a_stale_conflict(self) -> None:
		"""A field the tenant changed or deleted after the return does not refuse the next release."""
		port = self._interrupted([_field("custom_code", "Code"), _field("custom_gone", "Gone")], [])
		port.stored_fields = [_field("custom_code", "Code", "Int")]
		port.target_versions = {TRIAL_APP: "1.2.0"}
		port.incoming = [_shipped("custom_code", "Int"), _shipped("custom_gone", "Int")]

		Guard(port).before_migrate()
		snapshot_fields = port.load_snapshot()["fields"]
		self.assertEqual(
			[(row["fieldname"], row["fieldtype"]) for row in snapshot_fields], [("custom_code", "Int")]
		)


class TestUpgradeRecord(unittest.TestCase):
	"""Finding 2 and 3: a lasting record and the effective standard field."""

	def test_cc_p719_upgrade_record_names_kept_values_and_new_app_requirement(self) -> None:
		"""The record keeps before and after values and the app's new `reqd` and `default`."""
		field = _field("custom_code", "Code", reqd=0, default=None, description="Tenant note.")
		shipped = _shipped("custom_code", label="Code", reqd=1, default="A-0", description="App code.")
		port = FakeCustomizationUpgradePort(
			SITE_A, fields=[field], incoming=[shipped], adopted_standard_fields={(DOCTYPE, "custom_code")}
		)
		Guard(port).before_migrate()
		summary = Guard(port).after_migrate()

		app_settings = {row["property"]: (row["before"], row["after"]) for row in summary["app_settings"]}
		self.assertEqual(app_settings, {"reqd": (0, 1), "default": (None, "A-0")})
		record = port.history[-1]
		self.assertEqual((record["site"], record["target_versions"]), (SITE_A, {TRIAL_APP: "1.1.0"}))
		self.assertTrue(record["started_at"] and record["finished_at"])
		self.assertEqual(record["app_settings"], summary["app_settings"])
		self.assertEqual(
			[(row["property"], row["before"], row["after"]) for row in record["preserved_properties"]],
			[("description", "App code.", "Tenant note.")],
		)

	def test_cc_p719_adoption_compares_the_effective_standard_field(self) -> None:
		"""A length setter on the standard field makes it wide enough to adopt the tenant field."""
		field = _field("custom_ref", "Ref", length=200)
		port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[field],
			incoming=[_shipped("custom_ref", label="Ref")],
			adopted_standard_fields={(DOCTYPE, "custom_ref")},
		)
		port.live_setters[(DOCTYPE, "custom_ref")] = {"length": 255}
		Guard(port).before_migrate()
		summary = Guard(port).after_migrate()
		self.assertEqual((summary["promoted_fields"], summary["restored_fields"]), (1, 0))
		self.assertEqual(port.deleted_duplicates, [(DOCTYPE, "custom_ref")])

	def test_cc_p719_site_upgrade_writes_history_of_each_site(self) -> None:
		"""Real migrate: each site keeps its own record, and the upgrade report shows it."""
		bench = TrialBench(self)
		site_a, site_b = TrialTenantSite(SITE_A, bench), TrialTenantSite(SITE_B, bench)
		provider = TrialClusterSiteProvider({SITE_A: site_a, SITE_B: site_b})
		bench.write_release(
			"1.1.0", fields=[_docfield("title", "Data", reqd=1), _docfield("reference", "Data")]
		)
		with patch("frappe.translate.get_all_translations", return_value={}):
			done = StagedSiteUpgrade(
				provider, "custom01-110", "1.1.0", [SITE_A, SITE_B], group_size=2
			).run_next_group()
		self.assertEqual(done["status"], GROUP_DONE)
		for site in (site_a, site_b):
			with site.enter(ADMIN_USER):
				history = tenant_customizations.SiteCustomizationSource().upgrade_history()
				self.assertEqual([row["site"] for row in history], [site.name])
				self.assertEqual(tenant_customizations.upgrade_report()["history"], history)
				self.assertIsNone(tenant_customizations.SiteCustomizationSource().load_snapshot())


if __name__ == "__main__":
	unittest.main()
