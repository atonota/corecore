# SPDX-License-Identifier: MIT
"""CC-P719 sixth review: an adopted field keeps every setting and never loses its level.

1. `CustomField.on_trash` deletes every Property Setter of a field. The adoption writes all of
   them back, the level of `set_field_level` too. A setting that cannot return goes into the history.
2. The level of a field is the higher of the tenant's and the release's level.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from platform_core.access import field_level, tenant_customizations
from platform_core.tests.test_cc_p719 import (
	ADMIN_USER,
	DOCTYPE,
	SITE_A,
	TRIAL_APP,
	FakeCustomizationUpgradePort,
	TrialBench,
	TrialTenantSite,
	_docfield,
)

Guard = tenant_customizations.CustomizationUpgradeGuard
FIELD = "custom_cost"
RELEASE_FIELDS = [_docfield("title", "Data", label="Title", reqd=1), _docfield("reference", "Data", label="Reference")]
# Every kind of field setting a tenant can hold: (property, value, property type, meta value).
SETTINGS = [
	("label", "Cost Price", "Data", "Cost Price"),
	("hidden", "1", "Check", 1),
	("permlevel", "2", "Int", 2),
	("reqd", "1", "Check", 1),
	("default", "7", "Text", "7"),
	("read_only", "1", "Check", 1),
	("bold", "1", "Check", 1),
	("description", "Tenant cost note.", "Text", "Tenant cost note."),
	("length", "200", "Int", 200),
]


def _tenant_field(site: TrialTenantSite) -> None:
	frappe.get_doc({"doctype": "Custom Field", "dt": DOCTYPE, "fieldname": FIELD, "label": "Cost", "fieldtype": "Data"}).insert()


def _set_level(level: int) -> None:
	"""Set the level through the product function; `frappe.only_for` reads the local session."""
	frappe.local.session = frappe.session
	field_level.set_field_level(DOCTYPE, FIELD, level)


def _adopting_release(bench: TrialBench, version: str = "1.2.0", **standard) -> None:
	bench.write_release(version, fields=[*RELEASE_FIELDS, _docfield(FIELD, "Data", label="Cost", **standard)])


def _setter(prop: str, setting: str, property_type: str) -> dict:
	return {
		"doctype": "Property Setter", "doctype_or_field": "DocField", "doc_type": DOCTYPE, "field_name": FIELD,
		"property": prop, "value": setting, "property_type": property_type,
	}


class TestAdoptionKeepsEverySetter(unittest.TestCase):
	"""Finding 1: the delete of the adopted Custom Field drops no Property Setter of the field."""

	def test_cc_p719_adoption_keeps_level_set_with_set_field_level(self) -> None:
		bench = TrialBench(self)
		site = TrialTenantSite(SITE_A, bench)
		with site.enter(ADMIN_USER):
			_tenant_field(site)
			_set_level(2)
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(FIELD).permlevel, 2)
		_adopting_release(bench)
		site.run_migration()
		with site.enter(ADMIN_USER):
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(FIELD).is_custom_field, 0)
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(FIELD).permlevel, 2)

	def test_cc_p719_adoption_keeps_every_setting_type(self) -> None:
		for prop, setting, property_type, expected in SETTINGS:
			with self.subTest(prop=prop):
				bench = TrialBench(self)
				site = TrialTenantSite(SITE_A, bench)
				with site.enter(ADMIN_USER):
					_tenant_field(site)
					frappe.get_doc(_setter(prop, setting, property_type)).insert()
				_adopting_release(bench)
				site.run_migration()
				with site.enter(ADMIN_USER):
					adopted = frappe.get_meta(DOCTYPE).get_field(FIELD)
					self.assertEqual((adopted.is_custom_field, adopted.get(prop)), (0, expected))

	def test_cc_p719_setting_that_cannot_return_goes_into_the_history(self) -> None:
		port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[{"dt": DOCTYPE, "fieldname": FIELD, "fieldtype": "Data", "label": "Cost"}],
			incoming=[{"app": TRIAL_APP, "source": "doctype", "dt": DOCTYPE, "fieldname": FIELD, "fieldtype": "Data"}],
			adopted_standard_fields={(DOCTYPE, FIELD)},
		)
		port.live_setters[(DOCTYPE, FIELD)] = {"length": 200}
		failure = {"doctype": DOCTYPE, "fieldname": FIELD, "property": "length", "value": 200, "reason": "ValidationError"}
		Guard(port).before_migrate()
		with patch.object(port, "restore_field_setters", return_value=[failure]) as restore:
			summary = Guard(port).after_migrate()
		self.assertEqual(restore.call_args.args[2][0]["property"], "length")
		self.assertIn(failure, summary["dropped_properties"])
		self.assertIn(failure, port.history[-1]["dropped_properties"])

	def test_cc_p719_site_adapter_reports_a_setter_it_cannot_write(self) -> None:
		site = TrialTenantSite(SITE_A, TrialBench(self))
		with site.enter(ADMIN_USER):
			source = tenant_customizations.SiteCustomizationSource()
			rows = [{"property": "length", "value": "255", "property_type": "Int", "is_system_generated": 0}]
			with patch.object(frappe, "get_doc", side_effect=frappe.ValidationError("refused")):
				failed = source.restore_field_setters(DOCTYPE, "reference", rows)
		self.assertEqual([(row["property"], row["reason"]) for row in failed], [("length", "ValidationError")])


class TestHigherLevelWins(unittest.TestCase):
	"""Finding 2: neither the tenant nor the release lowers the level of a field."""

	def test_cc_p719_adoption_keeps_the_higher_level_of_the_release(self) -> None:
		bench = TrialBench(self)
		site = TrialTenantSite(SITE_A, bench)
		with site.enter(ADMIN_USER):
			_tenant_field(site)
			_set_level(1)
		_adopting_release(bench, permlevel=2)
		site.run_migration()
		with site.enter(ADMIN_USER):
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(FIELD).permlevel, 2)

	def test_cc_p719_adopted_custom_field_level_does_not_lower_the_release(self) -> None:
		port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[{"dt": DOCTYPE, "fieldname": FIELD, "fieldtype": "Data", "permlevel": 1}],
			incoming=[{"app": TRIAL_APP, "source": "doctype", "dt": DOCTYPE, "fieldname": FIELD, "fieldtype": "Data", "permlevel": 2}],
			adopted_standard_fields={(DOCTYPE, FIELD)},
		)
		Guard(port).before_migrate()
		summary = Guard(port).after_migrate()
		self.assertEqual([row for row in port.stored_properties if row["property"] == "permlevel"], [])
		# The standard level 2 is in place and no level is written, so the history records none.
		recorded = [*summary["app_settings"], *summary["preserved_properties"]]
		self.assertEqual([row for row in recorded if row["property"] == "permlevel"], [])

	def test_cc_p719_release_raising_a_tenant_field_level_is_kept(self) -> None:
		bench = TrialBench(self)
		site = TrialTenantSite(SITE_A, bench)
		with site.enter(ADMIN_USER):
			_tenant_field(site)
		synced = {"dt": DOCTYPE, "fieldname": FIELD, "fieldtype": "Data", "label": "Cost", "permlevel": 1}
		bench.write_release("1.1.0", fields=RELEASE_FIELDS, synced_custom_fields=[synced])
		site.run_migration()
		with site.enter(ADMIN_USER):
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(FIELD).permlevel, 1)
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(FIELD).label, "Cost")


if __name__ == "__main__":
	unittest.main()
