"""Local tests for the installed application manifest."""

from datetime import UTC, datetime
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core import hooks
from platform_core.api.app_modules import (
	approve_module_data_deletion,
	call,
	call_action,
	check_module_approval,
	check_module_install,
	get_manifest,
	get_marketplace_app_plans,
	install_marketplace_app,
	list_marketplace_apps,
	preview_market_closures,
	preview_module_removal,
	register_module_fields,
	run_extension_action,
	run_module_setup,
	run_module_upgrade,
	set_module_setting,
	set_module_state,
)

METHOD = "platform_core.api.app_modules.get_manifest"
FIXED_NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)


class TestAppModules(TestCase):
	def test_projects_installed_modules_and_visible_tools(self):
		screen = {"id": "overview", "title": "Overview", "internal": "not public"}
		topic = {"id": "start", "title": "Getting started"}
		visible_tool = SimpleNamespace(app="sample", name="sample_list", visible=lambda: True)
		hidden_tool = SimpleNamespace(app="sample", name="sample_admin", visible=lambda: False)
		uninstalled_tool = SimpleNamespace(app="missing", name="missing_list", visible=lambda: True)
		with (
			patch("platform_core.api.app_modules.require_session"),
			patch("platform_core.shell.app_modules.SystemClock.now", return_value=FIXED_NOW),
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps", return_value=["sample", "bare"]
			),
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda hook, **kwargs: {
					("app_module_screens", "sample"): [screen],
					("app_module_help_topics", "sample"): [topic],
					("app_module_screens", "missing"): [screen],
				}.get((hook, kwargs["app_name"]), []),
			) as get_hooks,
			patch(
				"platform_core.ai.registry.all_tools",
				return_value=[visible_tool, hidden_tool, uninstalled_tool],
			),
		):
			self.assertEqual(
				unwrap(get_manifest)(),
				{
					"version": 1,
					"apps": [
						{"name": "bare", "screens": [], "help_topics": [], "tools": []},
						{
							"name": "sample",
							"screens": [{"id": "overview", "title": "Overview"}],
							"help_topics": [topic],
							"tools": [{"name": "sample_list"}],
						},
					],
					"closed_apps": [],
					"extension_slots": [
						{"id": "action_menu", "version": 1},
						{"id": "list_selection", "version": 1},
						{"id": "record_detail", "version": 1},
					],
				},
			)

		self.assertNotIn("missing", [call.kwargs["app_name"] for call in get_hooks.call_args_list])

	def test_requires_session_before_discovery(self):
		with (
			patch("platform_core.api.app_modules.require_session", side_effect=PermissionError),
			patch("platform_core.api.app_modules.manifest_service") as manifest_service,
		):
			with self.assertRaises(PermissionError):
				unwrap(get_manifest)()
		manifest_service.assert_not_called()

	def test_get_manifest_guest_denied(self):
		guest = frappe._dict(user="Guest", sid="Guest")
		request = SimpleNamespace(cookies={})
		with (
			patch.object(frappe.local, "session", guest),
			patch.object(frappe.local, "session_obj", guest, create=True),
			patch.object(frappe.local, "request", request, create=True),
			patch.object(frappe.local, "response_headers", {}),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch.object(frappe, "_", lambda message, **kwargs: message),
			patch("platform_core.api.app_modules.manifest_service") as manifest_service,
			patch("platform_core.api.app_modules.app_tool_references") as tool_references,
		):
			with self.assertRaises(frappe.PermissionError):
				unwrap(get_manifest)()
			self.assertEqual(frappe.local.response_headers["Cache-Control"], "private, no-store")
		manifest_service.assert_not_called()
		tool_references.assert_not_called()

	def test_get_manifest_foreign_data_denied(self):
		sites = {
			"tenant-a.localhost": ["platform_core", "own_app"],
			"tenant-b.localhost": ["platform_core", "foreign_app"],
		}
		hooks_by_app = {
			("app_module_screens", "own_app"): [{"id": "own", "title": "Own", "tenant": "tenant-a"}],
			("app_module_screens", "foreign_app"): [{"id": "foreign", "title": "Foreign"}],
			("app_module_help_topics", "foreign_app"): [{"id": "foreign-help", "title": "Foreign help"}],
		}
		tools = [
			SimpleNamespace(app="own_app", name="own_list", visible=lambda: True),
			SimpleNamespace(app="foreign_app", name="foreign_list", visible=lambda: True),
			SimpleNamespace(app="own_app", name="own_admin", visible=lambda: False),
		]
		with (
			patch.object(frappe.local, "site", "tenant-a.localhost"),
			patch("platform_core.api.app_modules.require_session"),
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps",
				side_effect=lambda **kwargs: sites[frappe.local.site],
			),
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda hook, **kwargs: hooks_by_app.get((hook, kwargs["app_name"]), []),
			) as get_hooks,
			patch("platform_core.ai.registry.all_tools", return_value=tools),
		):
			manifest = unwrap(get_manifest)()

		self.assertEqual(
			manifest["apps"],
			[
				{
					"name": "own_app",
					"screens": [{"id": "own", "title": "Own"}],
					"help_topics": [],
					"tools": [{"name": "own_list"}],
				},
				{"name": "platform_core", "screens": [], "help_topics": [], "tools": []},
			],
		)
		self.assertNotIn("foreign", repr(manifest))
		self.assertNotIn("tenant", repr(manifest))
		self.assertNotIn("foreign_app", [call.kwargs["app_name"] for call in get_hooks.call_args_list])

	def test_call_guest_denied(self):
		self._guest_denied(call, "own_app", "list_notes")

	def test_run_extension_action_guest_denied(self):
		with patch("platform_core.api.app_modules.module_dispatcher") as dispatcher:
			self._guest_denied(run_extension_action, "own_app", "approve", "ORD-1")
		dispatcher.assert_not_called()

	def test_run_extension_action_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch("platform_core.api.app_modules.membership_ended", return_value=False),
			patch("platform_core.shell.app_modules._", lambda message, **kwargs: message),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch.object(frappe, "get_hooks") as get_hooks,
			patch("platform_core.api.app_modules.module_dispatcher") as dispatcher,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(run_extension_action)("foreign_app", "approve", "ORD-1", {"doctype": "User"})
		get_hooks.assert_not_called()
		dispatcher.assert_not_called()

	def test_set_module_state_guest_denied(self):
		self._guest_denied(set_module_state, "own_app", True)

	def test_set_module_setting_guest_denied(self):
		self._guest_denied(set_module_setting, "own_app", "color", "red")

	def test_set_module_setting_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch("platform_core.api.app_modules.ModuleSettings") as settings,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(set_module_setting)("foreign_app", "color", "red")
		settings.assert_not_called()

	def test_preview_module_removal_guest_denied(self):
		with patch("platform_core.api.app_modules.removal_preview") as preview:
			self._guest_denied(preview_module_removal, "own_app")
		preview.assert_not_called()

	def test_preview_module_removal_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch("platform_core.shell.app_modules.frappe.only_for"),
			patch("platform_core.shell.app_modules._", lambda message, **kwargs: message),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch("platform_core.api.app_modules.removal_preview") as preview,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(preview_module_removal)("foreign_app")
		preview.assert_not_called()

	def test_approve_module_data_deletion_guest_denied(self):
		with patch("platform_core.api.app_modules.approve_data_deletion") as approve:
			self._guest_denied(approve_module_data_deletion, "own_app", 3)
		approve.assert_not_called()

	def test_approve_module_data_deletion_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch("platform_core.shell.app_modules.frappe.only_for"),
			patch("platform_core.shell.app_modules._", lambda message, **kwargs: message),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch("platform_core.api.app_modules.approve_data_deletion") as approve,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(approve_module_data_deletion)("foreign_app", 3)
		approve.assert_not_called()

	def test_preview_market_closures_guest_denied(self):
		with patch("platform_core.api.app_modules.market_closure_preview") as preview:
			self._guest_denied(preview_market_closures)
		preview.assert_not_called()

	def test_preview_market_closures_foreign_data_denied(self):
		# A signed-in user without the System Manager role reads no module or tenant market data.
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch("platform_core.market_gate.frappe.only_for", side_effect=frappe.PermissionError) as only_for,
			patch("platform_core.api.app_modules.market_closure_preview") as preview,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(preview_market_closures)()
		only_for.assert_called_once_with("System Manager")
		preview.assert_not_called()

	def test_run_module_setup_guest_denied(self):
		with patch("platform_core.api.app_modules.module_setup") as setup:
			self._guest_denied(run_module_setup, "own_app")
		setup.assert_not_called()

	def test_register_module_fields_guest_denied(self):
		with patch("platform_core.api.app_modules.ModuleFields") as fields:
			self._guest_denied(register_module_fields, "own_app")
		fields.assert_not_called()

	def test_run_module_upgrade_guest_denied(self):
		with patch("platform_core.api.app_modules.module_upgrade") as upgrade:
			self._guest_denied(run_module_upgrade, "own_app")
		upgrade.assert_not_called()

	def test_run_module_upgrade_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch("platform_core.api.app_modules.module_upgrade") as upgrade,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(run_module_upgrade)("foreign_app")
		upgrade.assert_not_called()

	def test_call_action_guest_denied(self):
		self._guest_denied(call_action, "own.notes", "list_notes")

	def _guest_denied(self, endpoint, *args):
		guest = frappe._dict(user="Guest", sid="Guest")
		with (
			patch.object(frappe.local, "session", guest),
			patch.object(frappe.local, "session_obj", guest, create=True),
			patch.object(frappe.local, "request", SimpleNamespace(cookies={}), create=True),
			patch.object(frappe.local, "response_headers", {}),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch("platform_core.api.app_modules.Registry.current") as current,
			patch("platform_core.api.app_modules.InstalledModule") as target,
		):
			with self.assertRaises(frappe.PermissionError):
				unwrap(endpoint)(*args)
		current.assert_not_called()
		target.assert_not_called()

	def test_call_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch.object(frappe, "get_attr") as load,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(call)("foreign_app", "list_notes")
		load.assert_not_called()

	def test_set_module_state_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch("platform_core.api.app_modules.set_state") as save,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(set_module_state)("foreign_app", True)
		save.assert_not_called()

	def test_run_module_setup_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch("platform_core.api.app_modules.module_setup") as setup,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(run_module_setup)("foreign_app")
		setup.assert_not_called()

	def test_register_module_fields_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch("platform_core.api.app_modules.ModuleFields") as fields,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(register_module_fields)("foreign_app")
		fields.assert_not_called()

	def test_member_cannot_close_an_installed_module(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]) as installed,
			patch.object(frappe, "only_for", side_effect=frappe.PermissionError) as check,
			patch("platform_core.api.app_modules.set_state") as save,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(set_module_state)("own_app", False)
		check.assert_called_once_with("System Manager")
		installed.assert_not_called()
		save.assert_not_called()

	def test_check_module_install_guest_denied(self):
		guest = frappe._dict(user="Guest", sid="Guest")
		with (
			patch.object(frappe.local, "session", guest),
			patch.object(frappe.local, "session_obj", guest, create=True),
			patch.object(frappe.local, "request", SimpleNamespace(cookies={}), create=True),
			patch.object(frappe.local, "response_headers", {}),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch("platform_core.api.app_modules.compatibility_service") as service,
		):
			with self.assertRaises(frappe.PermissionError):
				unwrap(check_module_install)("own_app")
		service.assert_not_called()

	def test_check_module_install_foreign_data_denied(self):
		# A System Manager asks about an app that is not on this site's bench. Nothing is read.
		with (
			patch("platform_core.api.app_modules.require_session", return_value="admin@example.test"),
			patch.object(frappe, "only_for"),
			patch.object(frappe, "get_all_apps", return_value=["frappe", "platform_core", "own_app"]),
			patch.object(frappe, "get_app_source_path") as source,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(check_module_install)("foreign_app")
		source.assert_not_called()

	def test_member_cannot_check_a_module_install(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "only_for", side_effect=frappe.PermissionError) as check,
			patch.object(frappe, "get_app_source_path") as source,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(check_module_install)("own_app")
		check.assert_called_once_with("System Manager")
		source.assert_not_called()

	def test_check_module_approval_guest_denied(self):
		guest = frappe._dict(user="Guest", sid="Guest")
		with (
			patch.object(frappe.local, "session", guest),
			patch.object(frappe.local, "session_obj", guest, create=True),
			patch.object(frappe.local, "request", SimpleNamespace(cookies={}), create=True),
			patch.object(frappe.local, "response_headers", {}),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch("platform_core.api.app_modules.approval_service") as service,
		):
			with self.assertRaises(frappe.PermissionError):
				unwrap(check_module_approval)("own_app")
		service.assert_not_called()

	def test_check_module_approval_foreign_data_denied(self):
		# CC-67: a System Manager asks about an app that is not on this site's bench. Nothing is read.
		with (
			patch("platform_core.api.app_modules.require_session", return_value="admin@example.test"),
			patch.object(frappe, "only_for"),
			patch.object(frappe, "get_all_apps", return_value=["frappe", "platform_core", "own_app"]),
			patch.object(frappe, "get_site_config") as config,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(check_module_approval)("foreign_app")
		config.assert_not_called()

	def test_member_cannot_check_a_module_approval(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "only_for", side_effect=frappe.PermissionError) as check,
			patch.object(frappe, "get_site_config") as config,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(check_module_approval)("own_app")
		check.assert_called_once_with("System Manager")
		config.assert_not_called()

	def test_call_action_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="member@example.test"),
			patch.object(frappe, "get_installed_apps", return_value=["own_app"]),
			patch.object(frappe, "conf", frappe._dict(sdk_enabled_apps=["own_app", "foreign_app"])),
			patch.object(frappe, "get_hooks", return_value=[]),
			patch.object(frappe, "get_attr") as load,
		):
			with self.assertRaises(frappe.PermissionError):
				unwrap(call_action)("foreign_app.notes", "list_notes")
		load.assert_not_called()

	def test_endpoint_registration(self):
		self.assertNotIn(get_manifest, frappe.guest_methods)
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[get_manifest], ["GET"])
		self.assertIn(METHOD, hooks.website_user_allowed_methods)

	def test_list_marketplace_apps_guest_denied(self):
		with patch("platform_core.api.app_modules.marketplace_controller") as controller:
			self._guest_denied(list_marketplace_apps)
		controller.assert_not_called()

	def test_list_marketplace_apps_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="admin@foreign.example.test"),
			patch.object(frappe, "conf", frappe._dict(keycloak_organization_id="org-own")),
			patch.object(frappe.local, "site", "own.localhost"),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch.object(frappe, "_", lambda message, **kwargs: message),
			patch.object(frappe, "get_roles", return_value=["Tenant Admin"]),
			patch.object(frappe, "has_permission", return_value=True),
			patch("platform_core.identity.site_membership.active_membership", return_value=None),
			patch("platform_core.marketplace.PRESS_HTTP_POST") as press_http,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(list_marketplace_apps)()
		press_http.assert_not_called()

	def test_get_marketplace_app_plans_guest_denied(self):
		with patch("platform_core.api.app_modules.marketplace_controller") as controller:
			self._guest_denied(get_marketplace_app_plans, "crm_tr")
		controller.assert_not_called()

	def test_get_marketplace_app_plans_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="admin@foreign.example.test"),
			patch.object(frappe, "conf", frappe._dict(keycloak_organization_id="org-own")),
			patch.object(frappe.local, "site", "own.localhost"),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch.object(frappe, "_", lambda message, **kwargs: message),
			patch.object(frappe, "get_roles", return_value=["Tenant Admin"]),
			patch.object(frappe, "has_permission", return_value=True),
			patch("platform_core.identity.site_membership.active_membership", return_value=None),
			patch("platform_core.marketplace.PRESS_HTTP_POST") as press_http,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(get_marketplace_app_plans)("crm_tr")
		press_http.assert_not_called()

	def test_install_marketplace_app_guest_denied(self):
		with patch("platform_core.api.app_modules.marketplace_controller") as controller:
			self._guest_denied(install_marketplace_app, "crm_tr")
		controller.assert_not_called()

	def test_install_marketplace_app_foreign_data_denied(self):
		with (
			patch("platform_core.api.app_modules.require_session", return_value="admin@foreign.example.test"),
			patch.object(frappe, "conf", frappe._dict(keycloak_organization_id="org-own")),
			patch.object(frappe.local, "site", "own.localhost"),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch.object(frappe, "_", lambda message, **kwargs: message),
			patch.object(frappe, "get_roles", return_value=["Tenant Admin"]),
			patch.object(frappe, "has_permission", return_value=True),
			patch("platform_core.identity.site_membership.active_membership", return_value=None),
			patch("platform_core.marketplace.PRESS_HTTP_POST") as press_http,
			self.assertRaises(frappe.PermissionError),
		):
			unwrap(install_marketplace_app)("crm_tr", "crm-pro", True)
		press_http.assert_not_called()
