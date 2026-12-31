# SPDX-License-Identifier: MIT
"""CC-P719: an app Property Setter that only changes a field type must not cause a false conflict.

Frappe applies a `fieldtype` Property Setter on top of the field and keeps its other properties.
The upgrade guard must therefore compare only the new type, not missing options or length.
"""

from __future__ import annotations

import unittest

import frappe

from platform_core.access import api as access_api
from platform_core.access import tenant_customizations
from platform_core.site_upgrade import GROUP_DONE, StagedSiteUpgrade
from platform_core.tests.test_cc_p719 import (
	DOCTYPE,
	SITE_A,
	SITE_B,
	TENANT_ADMIN_USER,
	TRIAL_APP,
	FakeCustomizationUpgradePort,
	TrialBench,
	TrialClusterSiteProvider,
	TrialTenantSite,
	_docfield,
)

PRIORITY_OPTIONS = "Normal\nHigh"


def _priority_release(bench: TrialBench, release_version: str) -> None:
	"""Ship `priority` as Data and turn it into a Select with two app Property Setters."""
	setter = {"doctype_or_field": "DocField", "doc_type": DOCTYPE, "field_name": "priority", "is_system_generated": 0}
	bench.write_release(
		release_version,
		fields=[
			_docfield("title", "Data", label="Title", reqd=1),
			_docfield("reference", "Data", label="Reference"),
			_docfield("priority", "Data", label="Priority"),
		],
		synced_property_setters=[
			{**setter, "property": "fieldtype", "property_type": "Select", "value": "Select"},
			{**setter, "property": "options", "property_type": "Text", "value": PRIORITY_OPTIONS},
		],
	)


class TestFieldtypeSetterIsNoConflict(unittest.TestCase):
	"""Unchanged app type Property Setters keep later compatible upgrades running."""

	def test_cc_p719_guard_keeps_options_and_length_for_type_only_setter(self) -> None:
		"""The domain guard reads a type-only setter with the current options and length."""
		port = FakeCustomizationUpgradePort(
			SITE_A,
			properties=[{"doctype": DOCTYPE, "fieldname": "priority", "property": "label", "value": "Urgency"}],
			existing_fields={
				(DOCTYPE, "priority"): {"fieldname": "priority", "fieldtype": "Select", "options": PRIORITY_OPTIONS, "length": 0},
			},
			incoming=[
				{"app": TRIAL_APP, "source": "property_setter", "dt": DOCTYPE, "fieldname": "priority", "fieldtype": "Select", "type_only": True},
			],
		)
		self.assertEqual(tenant_customizations.CustomizationUpgradeGuard(port).inspect()["conflicts"], [])

		port.incoming[0]["fieldtype"] = "Int"
		conflicts = tenant_customizations.CustomizationUpgradeGuard(port).inspect()["conflicts"]
		self.assertEqual([(row["fieldname"], row["incoming_fieldtype"]) for row in conflicts], [("priority", "Int")])

	def test_cc_p719_upgrade_with_unchanged_type_setter_keeps_tenant_label(self) -> None:
		"""A later upgrade with the same type setter runs and keeps Tenant A's label only on Tenant A."""
		bench = TrialBench(self)
		site_a = TrialTenantSite(SITE_A, bench)
		site_b = TrialTenantSite(SITE_B, bench)
		provider = TrialClusterSiteProvider({SITE_A: site_a, SITE_B: site_b})

		_priority_release(bench, "1.1.0")
		first = StagedSiteUpgrade(provider, "custom01-110", "1.1.0", [SITE_A, SITE_B], group_size=2).run_next_group()
		self.assertEqual(first["status"], GROUP_DONE)
		with site_a.enter(TENANT_ADMIN_USER):
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field("priority").fieldtype, "Select")
			access_api.set_field_property(DOCTYPE, "priority", "label", "Urgency")

		_priority_release(bench, "1.2.0")
		second = StagedSiteUpgrade(provider, "custom01-120", "1.2.0", [SITE_A, SITE_B], group_size=2).run_next_group()
		self.assertEqual((second["status"], second["upgraded"]), (GROUP_DONE, [SITE_A, SITE_B]))

		with site_a.enter(TENANT_ADMIN_USER):
			priority = frappe.get_meta(DOCTYPE).get_field("priority")
			self.assertEqual((priority.fieldtype, priority.options, priority.label), ("Select", PRIORITY_OPTIONS, "Urgency"))
		with site_b.enter(TENANT_ADMIN_USER):
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field("priority").label, "Priority")


if __name__ == "__main__":
	unittest.main()
