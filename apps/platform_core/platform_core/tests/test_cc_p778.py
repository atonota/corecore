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
	"""Fields map to (hidden, permlevel). `levels` are the read levels the session user's roles reach."""

	def __init__(self, fields: dict[str, tuple[int, int]], levels: list[int]) -> None:
		self._fields = fields
		self._levels = levels
		self.name = "Demo Order"
		self.fields = [self.get_field(name) for name in fields]

	def get_field(self, name):
		if name not in self._fields:
			return None
		hidden, permlevel = self._fields[name]
		return SimpleNamespace(
			fieldname=name, hidden=hidden, permlevel=permlevel,
			fieldtype="Password" if name == "password" else "Data", mask=name == "masked",
		)

	def get_permitted_fieldnames(self, *, parenttype=None, user=None, permission_type="read"):
		return [field.fieldname for field in self.fields if field.permlevel in self._levels]

	def get_permlevel_access(self, permission_type="read", parenttype=None, *, user=None):
		return list(self._levels) if permission_type == "read" else []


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
# CC-P748: `margin` is a visible field at permission level 1.
METAS = {"Demo Order": {
	"customer": (0, 0), "cost_note": (1, 0), "margin": (0, 1),
	"password": (0, 0), "masked": (0, 0), "restricted": (0, 0),
}}


def _meta(doctype, levels=(0,)):
	if doctype not in METAS:
		raise frappe.DoesNotExistError(doctype)
	return _Meta(METAS[doctype], list(levels))


class SlotManifestCase(TestCase):
	def manifest(self, site: str, parts: list[dict], request: dict | None = None, levels=(0,), *, system_user=True) -> dict:
		from platform_core.shell.metadata_policy import MetadataPolicy

		tenant = TENANTS[site]
		hooks = {
			"app_module_extensions": list(parts),
			"app_module_actions": {"approve_order": [f"{APP}.api.approve_order"]},
		}
		with (
			patch("platform_core.api.app_modules.require_session"),
			patch("platform_core.shell.metadata.is_system_user", return_value=system_user),
			patch("platform_core.shell.metadata.load_metadata_policy",
				return_value=MetadataPolicy(restricted_fields={"Demo Order": {"restricted"}})),
			# A bench test run signs in as Administrator. The parts are built for a tenant member.
			patch.object(frappe.local, "session", frappe._dict(user="member@example.test")),
			patch("platform_core.api.app_modules.app_tool_references", return_value={}),
			patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=tenant["installed"]),
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda hook, **kwargs: hooks.get(hook, []) if kwargs.get("app_name") == APP else [],
			),
			patch("platform_core.shell.app_modules.frappe.get_roles", return_value=tenant["roles"]),
			patch(
				"platform_core.shell.app_modules.frappe.get_meta",
				side_effect=lambda doctype: _meta(doctype, levels),
			),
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


class TestRecordDetailFieldLevel(SlotManifestCase):
	def test_limited_member_sees_only_fields_shown_in_record(self):
		parts = [_part(id=name, field=name) for name in ("password", "masked", "restricted", "margin", "customer")]
		app = self.app(self.manifest("tenant-a.test", parts, levels=(0, 1), system_user=False))
		self.assertEqual([entry["field"] for entry in app["extensions"]], ["customer"])

	def test_cc_p748_record_detail_part_needs_read_access_to_its_field_level(self):
		"""CC-P748: a part on a field above the user's read levels is left out, whatever the panel sends."""
		parts = [_part(id="margin", field="margin"), _part()]
		panel = {"allowed": "1", "permission": "System Manager", "levels": [0, 1]}
		for levels, expected in (((0,), ["summary"]), ((0, 1), ["margin", "summary"])):
			with self.subTest(levels=levels):
				app = self.app(self.manifest("tenant-a.test", parts, panel, levels=levels))
				self.assertEqual([part["id"] for part in app["extensions"]], expected)
				self.assertNotIn("rejected_extensions", app)
