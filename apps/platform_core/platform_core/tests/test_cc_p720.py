# SPDX-License-Identifier: MIT
"""CC-P720 (HYB-CUSTOM02): a tenant customization does not widen the server permission boundary.

Expected behaviour from task CC-P720:

- A: the standard role check and the tenant guard decide a `Custom Field` write the same way on
  the panel API. An unauthorized role writes nothing. The authorized `Tenant Admin` adds a field
  on one tenant only, and Frappe's change history (`track_changes`) records it.
- B and boundary: no tenant setting turns on Frappe's "ignore user permissions" path. A new or
  changed tenant field cannot carry `ignore_user_permissions`, and the panel cannot show a hidden
  field that carries it. Frappe's own link search check stays closed after every refused write.

The two tenant sites, the roles and the `custom01` trial application come from the CC-P719 trial
harness. Only the Frappe site boundary is a test double. The guards and Frappe's
`validate_ignore_user_permissions` are the real code.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.desk import search
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from platform_core.access import api as access_api
from platform_core.tests.test_cc_p719 import (
	ADMIN_USER,
	CLERK_USER,
	DOCTYPE,
	SITE_A,
	TENANT_ADMIN_USER,
	TrialBench,
	TrialTenantSite,
	_docfield,
	_TrialMeta,
)

SITE_B = "custom02-b.localhost"
TENANT_FIELD = "custom_partner_order"
# A standard field of the trial type: hidden, and it ignores user permissions.
LOCKED_FIELD = "source_order"


def _link_field(**values) -> dict:
	return {
		"doctype": "Custom Field",
		"dt": DOCTYPE,
		"fieldname": TENANT_FIELD,
		"label": "Partner Order",
		"fieldtype": "Link",
		"options": DOCTYPE,
		**values,
	}


class TestCustomFieldPermissionBoundary(unittest.TestCase):
	def setUp(self) -> None:
		self.bench = TrialBench(self)
		self.bench.write_release(
			"1.0.0",
			fields=[
				_docfield("title", "Data", label="Title", reqd=1),
				_docfield("reference", "Data", label="Reference"),
				_docfield(LOCKED_FIELD, "Link", options=DOCTYPE, hidden=1, ignore_user_permissions=1),
			],
		)
		self.site_a = TrialTenantSite(SITE_A, self.bench)
		self.site_b = TrialTenantSite(SITE_B, self.bench)

	def frappe_search_ignores(self, fieldname: str) -> bool:
		"""Frappe's own answer: may the link search of `fieldname` skip user permissions?"""
		with (
			patch.object(search, "can_fill_form", return_value=True, create=True),
			patch.object(_TrialMeta, "get_table_fields", lambda meta: [], create=True),
		):
			try:
				return search.validate_ignore_user_permissions(DOCTYPE, fieldname, DOCTYPE)
			except frappe.ValidationError:
				return False

	def test_cc_p720_a_role_check_and_guard_agree_and_the_change_is_tracked(self) -> None:
		self.assertTrue(SpecifierSet(">=16.0.0,<17.0.0").contains(Version(frappe.__version__)))
		frappe_root = Path(frappe.__file__).resolve().parent
		self.assertIn("MIT License", (frappe_root.parent / "LICENSE").read_text(encoding="utf-8"))
		definition = frappe_root / "custom" / "doctype" / "custom_field" / "custom_field.json"
		self.assertEqual(json.loads(definition.read_text(encoding="utf-8"))["track_changes"], 1)

		with self.site_a.enter(CLERK_USER), self.assertRaises(frappe.PermissionError):
			frappe.get_doc(_link_field()).insert()
		self.assertEqual(self.site_a.custom_fields, {})

		with self.site_a.enter(TENANT_ADMIN_USER):
			frappe.get_doc(_link_field()).insert()
			self.assertFalse(self.frappe_search_ignores(TENANT_FIELD))
		stored = self.site_a.custom_fields[f"{DOCTYPE}-{TENANT_FIELD}"]
		self.assertEqual((stored["owner"], stored.get("ignore_user_permissions")), (TENANT_ADMIN_USER, None))
		self.assertEqual(self.site_b.custom_fields, {})

	def test_cc_p720_b_tenant_setting_does_not_turn_on_ignore_user_permissions(self) -> None:
		with self.site_a.enter(TENANT_ADMIN_USER):
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc(_link_field(ignore_user_permissions=1)).insert()
			self.assertEqual(self.site_a.custom_fields, {})

			doc = frappe.get_doc(_link_field()).insert()
			doc.ignore_user_permissions = 1
			with self.assertRaises(frappe.PermissionError):
				doc.save()
			self.assertFalse(self.site_a.custom_fields[doc.name].get("ignore_user_permissions"))
			self.assertFalse(self.frappe_search_ignores(TENANT_FIELD))

			# The panel shows the lock and refuses to show the hidden field.
			listed = access_api.list_field_properties(DOCTYPE)["fields"]
			self.assertTrue(next(row for row in listed if row["fieldname"] == LOCKED_FIELD)["hidden_locked"])
			with self.assertRaises(frappe.PermissionError):
				access_api.set_field_property(DOCTYPE, LOCKED_FIELD, "hidden", 0)
			self.assertEqual(self.site_a.property_setters, {})
			self.assertFalse(self.frappe_search_ignores(LOCKED_FIELD))
			# The label of the same field stays open.
			access_api.set_field_property(DOCTYPE, LOCKED_FIELD, "label", "Source Order")

		# A System Manager still sets the flag on purpose.
		with self.site_b.enter(ADMIN_USER):
			frappe.get_doc(_link_field(ignore_user_permissions=1)).insert()
		self.assertEqual(self.site_b.custom_fields[doc.name]["ignore_user_permissions"], 1)

	def test_previous_hidden_setting_cannot_be_removed_after_field_becomes_guarded(self):
		with self.site_a.enter(TENANT_ADMIN_USER):
			access_api.set_field_property(DOCTYPE, "reference", "hidden", 1)
			before = dict(self.site_a.property_setters)
			self.assertTrue(before)
			meta = frappe.get_meta(DOCTYPE)
			meta.get_field("reference").ignore_user_permissions = 1
			with patch.object(frappe, "get_meta", return_value=meta), self.assertRaises(frappe.PermissionError):
				access_api.remove_field_property(DOCTYPE, "reference", "hidden")
			self.assertEqual(self.site_a.property_setters, before)


if __name__ == "__main__":
	unittest.main()
