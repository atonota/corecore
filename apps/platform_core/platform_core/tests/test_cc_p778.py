# SPDX-License-Identifier: MIT
"""CC-P778: record detail, list selection and action menu slots in manifest v1.

The tests call the HTTP entry point `get_manifest` on two invented tenants. Each tenant has its own
installed apps, hook declarations, record types and user roles. No database or network is used.
"""

import frappe
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from platform_core.api.app_modules import get_manifest

APP = "demo_parts"
SLOTS = [
	{"id": "action_menu", "version": 1},
	{"id": "list_selection", "version": 1},
	{"id": "record_detail", "version": 1},
]


class _Meta:
	def __init__(self, fields: dict[str, int]) -> None:
		self._fields = fields

	def get_field(self, name):
		return SimpleNamespace(hidden=self._fields[name]) if name in self._fields else None


def _part(**changes) -> dict:
	declaration = {
		"id": "summary",
		"title": "Summary",
		"slot": "record_detail",
		"slot_version": 1,
		"doctype": "Demo Order",
		"field": "customer",
		"permission": "read",
	}
	declaration.update(changes)
	return {key: given for key, given in declaration.items() if given is not None}


PARTS = [
	_part(),
	_part(id="bulk-tag", title="Tag selected", slot="list_selection", field=None, permission=None),
	_part(id="approve", title="Approve", slot="action_menu", field=None, action="approve_order"),
]
TENANTS = {
	"tenant-a.test": {"installed": [APP], "roles": [f"{APP}.read"], "readable": {"Demo Order"}},
	"tenant-b.test": {"installed": [APP], "roles": [], "readable": set()},
}
METAS = {"Demo Order": _Meta({"customer": 0, "cost_note": 1})}


def _meta(doctype):
	if doctype not in METAS:
		raise frappe.DoesNotExistError(doctype)
	return METAS[doctype]


class SlotManifestCase(TestCase):
	def manifest(self, site: str, parts: list[dict], request: dict | None = None) -> dict:
		tenant = TENANTS[site]
		hooks = {
			"app_module_extensions": list(parts),
			"app_module_actions": {"approve_order": [f"{APP}.api.approve_order"]},
		}
		with (
			patch("platform_core.api.app_modules.require_session"),
			patch("platform_core.api.app_modules.app_tool_references", return_value={}),
			patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=tenant["installed"]),
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda hook, **kwargs: hooks.get(hook, []) if kwargs.get("app_name") == APP else [],
			),
			patch("platform_core.shell.app_modules.frappe.get_roles", return_value=tenant["roles"]),
			patch("platform_core.shell.app_modules.frappe.get_meta", side_effect=_meta),
			patch(
				"platform_core.shell.app_modules.frappe.has_permission",
				side_effect=lambda doctype, ptype="read", **kwargs: doctype in tenant["readable"],
			),
			patch("platform_core.shell.app_modules.closed_modules", return_value=set()),
		):
			return frappe.call(unwrap(get_manifest), **(request or {}))

	def app(self, manifest: dict) -> dict:
		return next(entry for entry in manifest["apps"] if entry["name"] == APP)


class TestNamedSlotsInManifest(SlotManifestCase):
	def test_cc_p778_a_slots_are_versioned_and_filtered_per_tenant(self):
		"""CC-P778-A: v1 lists the slot versions and each tenant's permitted parts only."""
		for request in ({}, {"version": "1"}, {"version": 1}):
			with self.subTest(request=request):
				manifest = self.manifest("tenant-a.test", PARTS, request)
				self.assertEqual(manifest["version"], 1)
				self.assertEqual(manifest["extension_slots"], SLOTS)
				app = self.app(manifest)
				self.assertEqual(
					[(part["id"], part["slot"], part["slot_version"]) for part in app["extensions"]],
					[("summary", "record_detail", 1), ("bulk-tag", "list_selection", 1), ("approve", "action_menu", 1)],
				)
				self.assertEqual(app["extensions"][0]["permission"], f"{APP}.read")
				self.assertEqual(app["extensions"][2]["action"], "approve_order")
				self.assertNotIn("rejected_extensions", app)
				# Old v1 fields stay in place for an older client.
				self.assertEqual(app["screens"], [])
				self.assertEqual(manifest["closed_apps"], [])
		other = self.manifest("tenant-b.test", PARTS)
		self.assertEqual(other["extension_slots"], SLOTS)
		self.assertNotIn("extensions", self.app(other))

	def test_cc_p778_b_conflicting_id_hidden_field_and_unknown_target_are_refused(self):
		"""CC-P778-B: a refused part is never listed, on either tenant, whatever the panel sends."""
		parts = [
			_part(id="twice"),
			_part(id=" TWICE ", title="Second"),
			_part(id="secret", field="cost_note"),
			_part(id="no-type", doctype="Missing Type"),
			_part(id="no-field", field="missing_field"),
			_part(id="no-slot", slot="sidebar"),
			_part(id="old-slot", slot_version=2),
			_part(id="no-action", slot="action_menu", field=None, action="delete_everything"),
			_part(id="foreign", permission="other_app.read"),
		]
		expected = [
			{"id": "twice", "reason": "duplicate_id"},
			{"id": "twice", "reason": "duplicate_id"},
			{"id": "secret", "reason": "hidden_field"},
			{"id": "no-type", "reason": "unknown_target"},
			{"id": "no-field", "reason": "unknown_target"},
			{"id": "no-slot", "reason": "unknown_slot"},
			{"id": "old-slot", "reason": "unsupported_slot_version"},
			{"id": "no-action", "reason": "unknown_target"},
			{"id": "foreign", "reason": "invalid_permission"},
		]
		for site in TENANTS:
			with self.subTest(site=site):
				app = self.app(self.manifest(site, parts, {"allowed": "1", "permission": "System Manager"}))
				self.assertEqual(app["extensions"], [])
				self.assertEqual(app["rejected_extensions"], expected)
