# SPDX-License-Identifier: MIT
"""CC-P779: the server checks role, record and tenant again when an action menu part runs.

The tests call the HTTP entry point `run_extension_action` on two invented tenants. Each tenant has its
own company setting, records, member and roles. The panel's access data is sent on every
request and must change nothing. No database or network is used.
"""

from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import run_extension_action
from platform_core.identity.site_membership import MEMBERSHIP_DOCTYPE

APP = "demo_parts"
USER = "member@example.test"
PARTS = [
	{
		"id": "summary",
		"title": "Summary",
		"slot": "record_detail",
		"slot_version": 1,
		"doctype": "Demo Order",
	},
	{
		"id": "approve",
		"title": "Approve",
		"slot": "action_menu",
		"slot_version": 1,
		"doctype": "Demo Order",
		"action": "approve_order",
		"permission": "approve",
	},
]
# The access decision a panel could send. The server must ignore it.
PANEL_ACCESS = {
	"allowed": 1,
	"permission": "System Manager",
	"roles": ["System Manager"],
	"site": "tenant-a.test",
}
TENANTS = {
	"tenant-a.test": {
		"company": "company-a",
		"member_of": "company-a",
		"roles": [f"{APP}.approve"],
		"records": {"ORD-A-1", "ORD-A-2"},
		"writable": {"ORD-A-1"},
	},
	"tenant-b.test": {
		"company": "company-b",
		"member_of": "company-b",
		"roles": [],
		"records": {"ORD-B-1"},
		"writable": set(),
	},
}


class _Site:
	"""One tenant site. The handler records each record it touched."""

	def __init__(self, site: str, **changes) -> None:
		self.site = site
		self.tenant = {**TENANTS[site], **changes}
		self.approved: list[dict] = []

		def approve_order(doctype: str, name: str, note: str | None = None):
			self.approved.append({"doctype": doctype, "name": name, "note": note})
			return {"approved": name}

		approve_order.__module__ = f"{APP}.api"
		self.handler = approve_order

	def hooks(self, hook: str, app_name: str | None = None, **_kwargs):
		declared = {
			"app_module_extensions": list(PARTS),
			"app_module_actions": {"approve_order": [f"{APP}.api.approve_order"]},
			"app_module_action_permissions": {"approve_order": "approve"},
		}
		return declared.get(hook, []) if app_name == APP else []

	def exists(self, doctype: str, filters):
		if doctype == MEMBERSHIP_DOCTYPE:
			found = filters.get("organization") == self.tenant["member_of"] and filters.get("user") == USER
			return "MEM-0001" if found else None
		return filters if doctype == "Demo Order" and filters in self.tenant["records"] else None

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, **_kwargs) -> bool:
		if doc is not None and doc not in self.tenant["records"]:
			# Frappe loads the named record first, so a record of another site is not found.
			raise frappe.DoesNotExistError(doc)
		if doctype != "Demo Order" or not self.tenant["roles"]:
			return False
		return doc is None or (ptype in {"read", "write"} and doc in self.tenant["writable"])

	def request(self, **kwargs):
		"""One POST to the part action entry of this site. Extra fields reach the server like panel data."""
		conf = frappe._dict(keycloak_organization_id=self.tenant["company"], identity_keycloak_only=1)
		with ExitStack() as stack:
			enter = stack.enter_context
			enter(patch("platform_core.api.app_modules.require_session", return_value=USER))
			enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
			enter(patch.object(frappe.local, "conf", conf))
			enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
			session = frappe._dict(user=USER, sid="sid", data=frappe._dict())
			enter(patch.object(frappe.local, "session", session))
			enter(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
			enter(patch.object(frappe.local, "db", SimpleNamespace(exists=self.exists), create=True))
			enter(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", {self.handler: ["POST"]}))
			enter(patch.object(frappe, "whitelisted", {self.handler}))
			enter(patch.object(frappe, "get_installed_apps", return_value=["frappe", "platform_core", APP]))
			enter(patch.object(frappe, "get_hooks", side_effect=self.hooks))
			enter(patch.object(frappe, "get_roles", return_value=self.tenant["roles"]))
			enter(patch.object(frappe, "get_meta", return_value=SimpleNamespace(get_field=lambda name: None)))
			enter(patch.object(frappe, "has_permission", side_effect=self.has_permission))
			enter(patch("platform_core.shell.app_modules.frappe.get_attr", return_value=self.handler))
			enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
			enter(patch("platform_core.shell.app_modules.frappe.get_site_config", return_value=conf))
			return frappe.call(unwrap(run_extension_action), **kwargs)


class TestPartActionIsCheckedOnTheServer(TestCase):
	def test_cc_p779_a_permitted_role_runs_the_part_action_on_its_own_record(self):
		"""CC-P779-A: a member with the part's role runs the action on a record it may change."""
		site = _Site("tenant-a.test")

		reply = site.request(
			module=APP,
			extension=" Approve ",
			name="ORD-A-1",
			params={"note": "checked", "doctype": "User", "name": "Administrator"},
			**PANEL_ACCESS,
		)

		self.assertEqual(reply, {"approved": "ORD-A-1"})
		# The record type comes from the server's part declaration, never from the request.
		self.assertEqual(site.approved, [{"doctype": "Demo Order", "name": "ORD-A-1", "note": "checked"}])

	def test_cc_p779_b_missing_role_record_or_tenant_is_refused_whatever_the_panel_sends(self):
		"""CC-P779-B: the action never runs without the role, the record or the tenant membership."""
		cases = {
			"role missing on tenant B": (_Site("tenant-b.test"), "approve", "ORD-B-1"),
			"record of tenant B on tenant A": (_Site("tenant-a.test"), "approve", "ORD-B-1"),
			"record without write access": (_Site("tenant-a.test"), "approve", "ORD-A-2"),
			"membership ended": (_Site("tenant-a.test", member_of=None), "approve", "ORD-A-1"),
			"member of tenant B only": (_Site("tenant-a.test", member_of="company-b"), "approve", "ORD-A-1"),
			"part is not an action": (_Site("tenant-a.test"), "summary", "ORD-A-1"),
			"unknown part": (_Site("tenant-a.test"), "delete_everything", "ORD-A-1"),
			"role removed after manifest": (
				_Site("tenant-a.test", roles=[f"{APP}.read"]),
				"approve",
				"ORD-A-1",
			),
		}
		for label, (site, extension, record) in cases.items():
			with self.subTest(label):
				with self.assertRaises(frappe.PermissionError):
					site.request(module=APP, extension=extension, name=record, **PANEL_ACCESS)
				self.assertEqual(site.approved, [])
