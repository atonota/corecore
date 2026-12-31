# SPDX-License-Identifier: MIT
"""CC-P719 fourth review: one rule decides between the release and the tenant in an unfinished upgrade.

1. A live value that equals the value of the release file goes back to the snapshot value. Any
   other live value wins. The rule covers every key, the label and hidden settings, empty values
   and deletions, and one table walks all of them.
2. A customization the tenant deleted does not come back. A System Manager can drop a stale snapshot.
3. An adopted field keeps its type, options and length setters after `CustomField.on_trash`.
4. A setting that cannot be restored and the reconciled differences go into the history.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from platform_core.access import tenant_customizations
from platform_core.access.upgrade_snapshot import VALUE_KEYS
from platform_core.tests.test_cc_p719 import (
	ADMIN_USER,
	DOCTYPE,
	SITE_A,
	TENANT_ADMIN_USER,
	TRIAL_APP,
	FakeCustomizationUpgradePort,
	TrialBench,
	TrialTenantSite,
)

Guard = tenant_customizations.CustomizationUpgradeGuard
NO_APP = object()  # The release file does not carry the setting.
CHECKS = ("reqd", "hidden", "read_only", "unique", "in_list_view", "in_standard_filter", "bold")
# (filled value, empty or base value) of each key of a tenant field.
FIELD_VALUES = {
	**{key: ("Tenant", None) for key in ("label", "options", "insert_after", "default", "description")},
	**{key: (1, 0) for key in CHECKS},
	"fieldtype": ("Small Text", "Data"),
	"length": (200, 0),
	"permlevel": (1, 0),
}
PROPERTY_VALUES = {"label": ("Tenant Label", ""), "hidden": ("1", "0")}
# (case, snapshot, release file, live, kept); "v" is the filled value and "e" the empty one.
CASES = (
	("app_write", "e", "v", "v", "e"),
	("app_wrote_empty", "v", "e", "e", "v"),
	("tenant_set", "e", "e", "v", "v"),
	("tenant_cleared", "v", "v", "e", "e"),
	("no_app_value", "v", NO_APP, "e", "e"),
)


def _field(fieldname: str, **spec) -> dict:
	return {"dt": DOCTYPE, "fieldname": fieldname, "fieldtype": "Data", "label": "Base", **spec}


def _prop(fieldname: str, prop: str, setting: str) -> dict:
	return {"doctype": DOCTYPE, "fieldname": fieldname, "property": prop, "value": setting}


def _write(fieldname: str, source: str = "custom_fields", **spec) -> dict:
	return {"app": TRIAL_APP, "source": source, "dt": DOCTYPE, "fieldname": fieldname, "fieldtype": "Data", **spec}


def _stale(port: FakeCustomizationUpgradePort, fields: list, properties: list, app_writes: list) -> None:
	port.snapshots[SITE_A] = {"site": SITE_A, "fields": fields, "properties": properties, "app_writes": app_writes}


class TestOneReconcileRule(unittest.TestCase):
	"""Findings 1 and 2: one rule for every key, setting, empty value and deletion."""

	def test_cc_p719_every_key_setting_and_deletion_follows_one_rule(self) -> None:
		"""A release file may write a tenant row with `is_system_generated` on; the rule is the same."""
		for flag in (0, 1):
			with self.subTest(is_system_generated=flag):
				self._walk_every_key(flag)

	def _walk_every_key(self, flag: int) -> None:
		old_fields, live_fields, old_props, live_props, writes, expected = [], [], [], [], [], {}
		self.assertEqual(set(FIELD_VALUES), set(VALUE_KEYS))
		for key, values in FIELD_VALUES.items():
			for case, old, app, live, kept in CASES:
				pick = dict(zip("ve", values, strict=True))
				name = f"custom_{key}_{case}"
				old_fields.append(_field(name, **{key: pick[old]}))
				live_fields.append(_field(name, is_system_generated=flag, **{key: pick[live]}))
				if app is not NO_APP:
					writes.append(_write(name, **{key: pick[app]}))
				expected[("field", name, key)] = pick[kept]
		for prop, values in PROPERTY_VALUES.items():
			for case, old, app, live, kept in CASES:
				pick = dict(zip("ve", values, strict=True))
				name = f"title_{prop}_{case}"
				old_props.append(_prop(name, prop, pick[old]))
				live_props.append({**_prop(name, prop, pick[live]), "is_system_generated": flag})
				if app is not NO_APP:
					writes.append(_write(name, "property_setter", setter={prop: pick[app]}))
				expected[("property", name, prop)] = pick[kept]
		# Deletions: the tenant deleted a field or a setting, or a standard field adopted the field.
		old_fields += [_field("custom_gone"), _field("custom_gone_app"), _field("custom_adopted")]
		live_fields.append(_field("custom_new"))
		old_props += [_prop("title", "label", "Gone"), _prop("custom_adopted", "label", "Kept")]
		writes += [
			_write("custom_gone_app", label="App"),
			_write("custom_adopted", "doctype"),
			_write("title", "property_setter", setter={"label": "App"}),
		]
		port = FakeCustomizationUpgradePort(SITE_A, fields=live_fields, properties=live_props)
		_stale(port, old_fields, old_props, writes)

		inspection = Guard(port).before_migrate()
		snapshot = port.load_snapshot()
		fields = {row["fieldname"]: row for row in snapshot["fields"]}
		props = {(row["fieldname"], row["property"]): row["value"] for row in snapshot["properties"]}
		for (kind, name, key), kept in expected.items():
			with self.subTest(kind=kind, target=name):
				actual = fields[name].get(key) if kind == "field" else props[(name, key)]
				self.assertTrue(tenant_customizations.same_setting(actual, kept), (actual, kept))
		self.assertEqual({"custom_gone", "custom_gone_app"} & set(fields), set())
		self.assertIn("custom_adopted", fields)
		self.assertIn("custom_new", fields)
		self.assertNotIn(("title", "label"), props)
		self.assertEqual(props[("custom_adopted", "label")], "Kept")
		kept_sides = {row["kept"] for row in inspection["snapshot"]["reconciled"]}
		self.assertEqual(kept_sides, {"snapshot", "live"})
		Guard(port).after_migrate()
		restored = {row["fieldname"] for row in port.tenant_fields()}
		self.assertLessEqual({name for kind, name, _key in expected if kind == "field"}, restored)
		restored_props = {(row["fieldname"], row["property"]) for row in port.tenant_properties()}
		self.assertLessEqual({(name, key) for kind, name, key in expected if kind == "property"}, restored_props)

	def test_cc_p719_tenant_deletion_is_not_restored_and_differences_are_recorded(self) -> None:
		port = FakeCustomizationUpgradePort(SITE_A, fields=[_field("custom_keep")])
		_stale(port, [_field("custom_keep"), _field("custom_gone")], [_prop("title", "hidden", "1")], [])
		Guard(port).before_migrate()
		summary = Guard(port).after_migrate()
		self.assertEqual([row["fieldname"] for row in port.stored_fields], ["custom_keep"])
		self.assertEqual(port.stored_properties, [])
		self.assertEqual(summary["restored_properties"], 0)
		self.assertEqual(
			{(row["fieldname"], row["setting"], row["kept"]) for row in port.history[-1]["reconciled"]},
			{("custom_gone", "present", "live"), ("title", "hidden", "live")},
		)


class TestStaleSnapshotDiscard(unittest.TestCase):
	"""Finding 2: an authorized path drops a stale snapshot, so migrate is not locked for good."""

	def setUp(self) -> None:
		patcher = patch("frappe.translate.get_all_translations", return_value={})
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_cc_p719_operator_discards_a_stale_snapshot_and_migrate_runs_again(self) -> None:
		live = _field("custom_code", fieldtype="Int")
		port = FakeCustomizationUpgradePort(SITE_A, fields=[live], incoming=[_write("custom_code", fieldtype="Int")])
		_stale(port, [_field("custom_code")], [], [_write("custom_code", fieldtype="Int")])
		with self.assertRaises(tenant_customizations.CustomizationUpgradeConflictError):
			Guard(port).before_migrate()
		with self.assertRaises(tenant_customizations.CustomizationUpgradeConflictError):
			Guard(port).before_migrate()

		entry = tenant_customizations.discard_snapshot(port)
		self.assertTrue(entry["discarded"])
		self.assertEqual(port.history[-1], entry)
		self.assertTrue(Guard(port).before_migrate()["compatible"])

	def test_cc_p719_only_a_system_manager_discards_the_site_snapshot(self) -> None:
		site = TrialTenantSite(SITE_A, TrialBench(self))
		with site.enter(ADMIN_USER):
			tenant_customizations.SiteCustomizationSource().save_snapshot({"site": SITE_A, "fields": [], "properties": []})
		with site.enter(TENANT_ADMIN_USER), self.assertRaises(frappe.PermissionError):
			tenant_customizations.discard_upgrade_snapshot()
		with site.enter(ADMIN_USER):
			self.assertTrue(tenant_customizations.discard_upgrade_snapshot()["discarded"])
			frappe.db.commit()
			source = tenant_customizations.SiteCustomizationSource()
			self.assertIsNone(source.load_snapshot())
			self.assertTrue(source.upgrade_history()[-1]["discarded"])


class TestAdoptedFieldSetters(unittest.TestCase):
	"""Finding 3: the delete of an adopted Custom Field removes its setters; they are written back."""

	def test_cc_p719_adopted_field_keeps_its_length_setter(self) -> None:
		port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[_field("custom_ref", length=200)],
			incoming=[_write("custom_ref", "doctype", label="Ref")],
			adopted_standard_fields={(DOCTYPE, "custom_ref")},
		)
		port.live_setters[(DOCTYPE, "custom_ref")] = {"length": 255, "options": "Ref"}
		Guard(port).before_migrate()
		self.assertEqual(Guard(port).after_migrate()["promoted_fields"], 1)
		self.assertEqual(port.live_setters[(DOCTYPE, "custom_ref")], {"length": 255, "options": "Ref"})

	def test_cc_p719_site_adapter_writes_the_setters_back(self) -> None:
		site = TrialTenantSite(SITE_A, TrialBench(self))
		with site.enter(ADMIN_USER):
			source = tenant_customizations.SiteCustomizationSource()
			rows = [{"property": "length", "value": "255", "property_type": "Int", "is_system_generated": 0}]
			self.assertEqual(source.restore_field_setters(DOCTYPE, "reference", rows), [])
			self.assertEqual(source.field_setters(DOCTYPE, "reference"), {"length": 255})


class TestDroppedSettingsRecord(unittest.TestCase):
	"""Finding 4: a hidden setting that cannot apply is recorded, not dropped in silence."""

	def test_cc_p719_dropped_hidden_setting_goes_into_the_history(self) -> None:
		port = FakeCustomizationUpgradePort(SITE_A, properties=[_prop("title", "hidden", "1")])
		Guard(port).before_migrate()
		with patch.object(port, "ensure_tenant_property", return_value="hidden_mandatory_without_default"):
			summary = Guard(port).after_migrate()
		dropped = [(row["fieldname"], row["reason"]) for row in summary["dropped_properties"]]
		self.assertEqual(dropped, [("title", "hidden_mandatory_without_default")])
		self.assertEqual(port.history[-1]["dropped_properties"], summary["dropped_properties"])

	def test_cc_p719_site_adapter_names_why_a_hidden_setting_is_not_restored(self) -> None:
		site = TrialTenantSite(SITE_A, TrialBench(self))
		with site.enter(ADMIN_USER):
			outcome = tenant_customizations.SiteCustomizationSource().ensure_tenant_property(
				_prop("title", "hidden", "1")
			)
		self.assertEqual(outcome, "hidden_mandatory_without_default")


if __name__ == "__main__":
	unittest.main()
