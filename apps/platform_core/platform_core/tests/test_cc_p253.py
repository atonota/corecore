# SPDX-License-Identifier: MIT
"""CC-P253: update module workspace visibility and refuse module endpoints on subscription change.

Expected behaviour comes from task CC-P253 (requirement SA-16):

- CC-P253-A ("an application's subscription opens"): once a subscription event activates an
  application's plan with capabilities, the module's workspace becomes visible on the server.
- CC-P253-B ("subscription ends"): once the subscription ends, the module's workspace is hidden
  on the server and the module's endpoints refuse with HTTP 403 PermissionError.
- The visibility decision comes from the plan capabilities in `platform_core.subscription`.
- Server authorization is never bound to workspace visibility: hiding a workspace in the layout
  does not block an entitled endpoint call, and forcing a workspace visible in storage never
  opens an ended subscription's endpoints.

Each test opens its own isolated cc-p253 company site with invented sample records and a local
Press stand-in, so no two tests share state and no network request leaves the process.
"""

import sys
import unittest
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from platform_core.tests.cc_p253_site_sandbox import (
	PRESS_BASE_URL,
	REAL_FRAPPE,
	SAMPLE_APP,
	WORKSPACE_CAPABILITY,
	WRITE_CAPABILITY,
	CcP253SiteSandbox,
	PermissionDeniedError,
	PressSubscriptionStandIn,
	_build_stand_in,
	api_app_modules,
	subscription,
)


class TestCcP253SubscriptionWorkspaceVisibility(unittest.TestCase):
	"""Acceptance tests for CC-P253-A and CC-P253-B through the product entry points."""

	def test_cc_p253_a_opening_subscription_makes_module_workspace_visible(self) -> None:
		site = CcP253SiteSandbox(
			"cc-p253-a.example.test",
			initial_plan=None,
			initial_enabled=0,
			workspace_initially_hidden=1,
		)
		site.press.status_code = 401

		# Before subscription opens, the workspace is hidden and the manifest omits the module.
		self.assertFalse(site.workspace_visible_in_site_table())
		self.assertNotIn(SAMPLE_APP, [entry["name"] for entry in site.read_manifest()["apps"]])

		# CC-P253-A: Press activates the "growth" subscription and delivers the confirmed payment notice.
		site.press.status_code = 200
		site.press.plan = "growth"
		site.press.enabled = 1
		notice_reply = site.send_payment_notice(plan="growth", enabled=1)

		self.assertEqual(notice_reply, {"accepted": True})
		self.assertTrue(site.workspace_visible_in_site_table())
		self.assertTrue(site.workspace_visible_in_site_table("Core Home"))

		manifest = site.read_manifest()
		listed_apps = {entry["name"]: entry for entry in manifest["apps"]}
		self.assertIn(SAMPLE_APP, listed_apps)
		self.assertEqual(
			listed_apps[SAMPLE_APP]["screens"],
			[{"id": "catalog", "title": "Catalog Workspace"}],
		)
		self.assertEqual(site.call_module("list_entries"), [{"name": "CAT-0001", "title": "Sample Screw M6"}])
		self.assertEqual(site.call_sdk_action("list_entries"), [{"name": "CAT-0001", "title": "Sample Screw M6"}])

	def test_cc_p253_b_ending_subscription_hides_workspace_and_refuses_module_endpoints(self) -> None:
		site = CcP253SiteSandbox(
			"cc-p253-b.example.test",
			initial_plan="growth",
			initial_enabled=1,
			workspace_initially_hidden=0,
		)
		self.assertTrue(site.workspace_visible_in_site_table())
		self.assertIn(SAMPLE_APP, [entry["name"] for entry in site.read_manifest()["apps"]])
		self.assertEqual(len(site.call_module("list_entries")), 1)
		site.invocation_log.clear()

		# CC-P253-B: the subscription ends at Press and the verified notice reaches the site.
		site.press.enabled = 0
		notice_reply = site.send_payment_notice(plan="growth", enabled=0)
		self.assertEqual(notice_reply, {"accepted": True})

		# Expected 1: the module's workspace is hidden on the server, while core workspaces remain.
		self.assertFalse(site.workspace_visible_in_site_table())
		self.assertTrue(site.workspace_visible_in_site_table("Core Home"))
		self.assertNotIn(SAMPLE_APP, [entry["name"] for entry in site.read_manifest()["apps"]])

		# Expected 2: every module endpoint refuses with 403 PermissionError before running module code.
		with self.assertRaises(PermissionDeniedError) as refused_call:
			site.call_module("list_entries")
		self.assertEqual(refused_call.exception.http_status_code, 403)

		with self.assertRaises(PermissionDeniedError) as refused_write:
			site.call_module("add_entry", {"title": "Blocked Bolt"})
		self.assertEqual(refused_write.exception.http_status_code, 403)

		with self.assertRaises(PermissionDeniedError) as refused_sdk:
			site.call_sdk_action("list_entries")
		self.assertEqual(refused_sdk.exception.http_status_code, 403)

		with self.assertRaises(PermissionDeniedError) as refused_direct:
			site.guard_direct_route(f"/api/method/{SAMPLE_APP}.api.list_entries")
		self.assertEqual(refused_direct.exception.http_status_code, 403)

		with self.assertRaises(PermissionDeniedError) as refused_insert:
			site.insert_module_record()
		self.assertEqual(refused_insert.exception.http_status_code, 403)

		self.assertEqual(site.invocation_log, [])
		# Existing customer records are preserved intact.
		self.assertEqual(site.entries, [{"name": "CAT-0001", "title": "Sample Screw M6"}])

	def test_visibility_comes_from_plan_capabilities_on_plan_events(self) -> None:
		site = CcP253SiteSandbox(
			"cc-p253-capabilities.example.test",
			initial_plan="empty",
			initial_enabled=1,
			workspace_initially_hidden=0,
		)
		# Even when `enabled=1`, a plan with no capabilities hides the module workspace and refuses endpoints.
		site.trigger_update_hook()
		self.assertFalse(site.workspace_visible_in_site_table())
		with self.assertRaises(PermissionDeniedError):
			site.call_module("list_entries")

		# An upgrade plan event granting capabilities opens the workspace in the same session.
		site.config["platform_plan_events"] = {SAMPLE_APP: {"plan": "growth", "version": 1}}
		site.trigger_update_hook()
		self.assertTrue(site.workspace_visible_in_site_table())
		self.assertIn(SAMPLE_APP, [entry["name"] for entry in site.read_manifest()["apps"]])
		self.assertEqual(len(site.call_module("list_entries")), 1)

		# If rollout closes the capability for this company site, plan capability evaluation hides it again.
		site.config["platform_rollouts"] = {
			SAMPLE_APP: {
				WORKSPACE_CAPABILITY: {"enabled": False, "companies": [site.site]},
				WRITE_CAPABILITY: {"enabled": False, "companies": [site.site]},
			}
		}
		site.trigger_update_hook()
		self.assertFalse(site.workspace_visible_in_site_table())
		with self.assertRaises(PermissionDeniedError):
			site.call_module("list_entries")

	def test_authorization_is_never_bound_to_workspace_visibility(self) -> None:
		active_site = CcP253SiteSandbox(
			"cc-p253-auth-active.example.test",
			initial_plan="growth",
			initial_enabled=1,
		)
		# Hiding the workspace layout on an active subscription does NOT block authorized endpoint calls.
		active_site.force_workspace_layer_visibility("Hidden")
		self.assertFalse(active_site.workspace_visible_in_site_table())
		self.assertEqual(len(active_site.call_module("list_entries")), 1)
		self.assertEqual(len(active_site.call_sdk_action("list_entries")), 1)

		# User and record permission checks still refuse unauthorized callers even when workspace is visible.
		active_site.force_workspace_layer_visibility("Visible")
		active_site.record_readable = False
		with self.assertRaises(PermissionDeniedError):
			active_site.call_module("list_entries")
		with self.assertRaises(PermissionDeniedError):
			active_site.call_sdk_action("list_entries")
		active_site.record_readable = True
		active_site.user = "Guest"
		with self.assertRaises(PermissionDeniedError):
			active_site.call_module("list_entries")

		# Conversely, forcing a workspace visible in storage after subscription expiry NEVER opens endpoints.
		expired_site = CcP253SiteSandbox(
			"cc-p253-auth-expired.example.test",
			initial_plan="growth",
			initial_enabled=1,
		)
		expired_site.press.access_ends_at = expired_site.clock_seconds - 1
		expired_site.trigger_update_hook()
		self.assertFalse(expired_site.workspace_visible_in_site_table())

		expired_site.force_workspace_layer_visibility("Visible")
		self.assertNotIn(SAMPLE_APP, [entry["name"] for entry in expired_site.read_manifest()["apps"]])
		with self.assertRaises(PermissionDeniedError):
			expired_site.call_module("list_entries")
		with self.assertRaises(PermissionDeniedError):
			expired_site.call_sdk_action("list_entries")
		with self.assertRaises(PermissionDeniedError):
			expired_site.guard_direct_route(f"/api/method/{SAMPLE_APP}.api.list_entries")

	def test_two_company_sites_stay_isolated_and_service_validates_constructor_dependencies(self) -> None:
		alpha = CcP253SiteSandbox("cc-p253-alpha.example.test", initial_plan="growth", initial_enabled=1)
		beta = CcP253SiteSandbox("cc-p253-beta.example.test", initial_plan="growth", initial_enabled=1)

		alpha.press.status_code = 401
		alpha.send_payment_notice(plan=None, enabled=0)

		self.assertFalse(alpha.workspace_visible_in_site_table())
		self.assertTrue(beta.workspace_visible_in_site_table())
		with self.assertRaises(PermissionDeniedError):
			alpha.call_module("list_entries")
		self.assertEqual(len(beta.call_module("list_entries")), 1)

		service_cls = getattr(subscription, "ModuleWorkspaceVisibilityService", None)
		self.assertIsNotNone(service_cls, "ModuleWorkspaceVisibilityService must be defined in subscription.py")
		valid_gate = SimpleNamespace(workspace_visible=lambda *_a, **_k: True)
		valid_store = SimpleNamespace(
			list_workspaces=lambda _app: (),
			set_visibility=lambda _ws, *, visible: False,
			invalidate_navigation=lambda: None,
		)
		with self.assertRaises(subscription.MissingServiceError):
			service_cls(None, valid_store)
		with self.assertRaises(subscription.MissingServiceError):
			service_cls(valid_gate, None)


@unittest.skipUnless(REAL_FRAPPE, "Real Frappe workspace layer and bootstrap require a Frappe site.")
class TestCcP253RealFrappeSite(unittest.TestCase):
	"""End-to-end integration on a real Frappe site with Custom Workspace and shell bootstrap."""

	WORKSPACE_NAME = "CC P253 Live Workspace"
	MODULE_DEF_NAME = "CC P253 Live Module"
	LIVE_APP = "cc_p253_live_app"

	def setUp(self) -> None:
		import frappe

		self.frappe = frappe
		frappe.set_user("Administrator")
		self._cleanup_records()
		frappe.flags.in_install = True
		try:
			frappe.get_doc(
				{
					"doctype": "Module Def",
					"module_name": self.MODULE_DEF_NAME,
					"app_name": self.LIVE_APP,
					"custom": 1,
				}
			).insert(ignore_if_duplicate=True)
		finally:
			frappe.flags.in_install = False
		frappe.get_doc(
			{
				"doctype": "Workspace",
				"label": self.WORKSPACE_NAME,
				"title": self.WORKSPACE_NAME,
				"public": 1,
				"for_user": "",
				"module": self.MODULE_DEF_NAME,
				"content": "[]",
				"sequence_id": 9253.0,
				"is_hidden": 1,
			}
		).insert()
		frappe.db.set_value("Workspace", self.WORKSPACE_NAME, "standard", 1, update_modified=False)
		self.addCleanup(self._cleanup_records)

	def _cleanup_records(self) -> None:
		frappe = self.frappe
		if frappe.db.exists("Custom Workspace", self.WORKSPACE_NAME):
			frappe.delete_doc("Custom Workspace", self.WORKSPACE_NAME, force=True)
		frappe.db.delete("Workspace", {"module": self.MODULE_DEF_NAME})
		frappe.db.delete("Workspace", {"name": self.WORKSPACE_NAME})
		for child_dt in ("Has Role", "Workspace Link"):
			frappe.db.delete(child_dt, {"parenttype": "Workspace", "parent": self.WORKSPACE_NAME})
		frappe.db.delete("Module Def", {"name": self.MODULE_DEF_NAME})
		frappe.clear_cache()

	def test_live_frappe_workspace_opens_and_hides_across_bootstrap_and_manifest(self) -> None:
		from platform_core.access import workspace_layout
		from platform_core.shell.bootstrap import get_bootstrap

		frappe = self.frappe
		site_name = frappe.local.site
		secret_key = uuid4().hex
		press_stand_in = PressSubscriptionStandIn(
			site=site_name,
			app=self.LIVE_APP,
			secret_key=secret_key,
			plan="growth",
			enabled=1,
		)
		base_installed = list(frappe.get_installed_apps())
		live_conf = frappe._dict(
			{
				**dict(frappe.conf),
				"press_subscription_url": PRESS_BASE_URL,
				f"sk_{self.LIVE_APP}": secret_key,
				"platform_subscriptions": {
					self.LIVE_APP: {
						"enabled": True,
						"permission_doctype": "ToDo",
						"plans": {
							"growth": {"features": [WORKSPACE_CAPABILITY]},
						},
					}
				},
			}
		)
		fake_app_pkg = _build_stand_in(self.LIVE_APP)
		fake_app_pkg.__path__ = []
		fake_app_hooks = _build_stand_in(
			f"{self.LIVE_APP}.hooks",
			app_module_screens=[{"id": "live-catalog", "title": "Live Catalog"}],
			app_module_help_topics=[],
		)
		with (
			patch.dict(
				sys.modules,
				{
					self.LIVE_APP: fake_app_pkg,
					f"{self.LIVE_APP}.hooks": fake_app_hooks,
				},
			),
			patch.object(frappe.local, "conf", live_conf),
			patch.object(
				frappe,
				"get_installed_apps",
				side_effect=lambda **_kw: [*base_installed, self.LIVE_APP],
			),
			patch.object(
				subscription,
				"requests",
				SimpleNamespace(post=press_stand_in.post, RequestException=OSError),
			),
			patch.object(api_app_modules, "require_session", return_value="Administrator"),
		):
			# CC-P253-A: opening subscription makes the initially hidden standard workspace visible.
			unwrap(subscription.payment_notice)(app=self.LIVE_APP, plan="growth", enabled=1)
			rows_open = {row["name"]: row for row in workspace_layout.list_workspaces()["workspaces"]}
			self.assertEqual(rows_open[self.WORKSPACE_NAME]["hidden"], 0)
			boot_open = get_bootstrap("Administrator")
			self.assertIn(self.WORKSPACE_NAME, {ws["name"] for ws in boot_open["workspaces"]})
			manifest_open = unwrap(api_app_modules.get_manifest)()
			self.assertIn(self.LIVE_APP, {entry["name"] for entry in manifest_open["apps"]})

			# CC-P253-B: ending subscription hides the workspace in Custom Workspace, bootstrap and manifest.
			press_stand_in.enabled = 0
			unwrap(subscription.payment_notice)(app=self.LIVE_APP, plan="growth", enabled=0)
			rows_closed = {row["name"]: row for row in workspace_layout.list_workspaces()["workspaces"]}
			self.assertEqual(rows_closed[self.WORKSPACE_NAME]["hidden"], 1)
			boot_closed = get_bootstrap("Administrator")
			self.assertNotIn(self.WORKSPACE_NAME, {ws["name"] for ws in boot_closed["workspaces"]})
			manifest_closed = unwrap(api_app_modules.get_manifest)()
			self.assertNotIn(self.LIVE_APP, {entry["name"] for entry in manifest_closed["apps"]})
			with self.assertRaises(frappe.PermissionError):
				unwrap(api_app_modules.call)(module=self.LIVE_APP, action="list_entries")


if __name__ == "__main__":
	unittest.main()
