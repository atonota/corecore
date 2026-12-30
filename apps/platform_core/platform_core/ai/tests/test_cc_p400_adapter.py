# SPDX-License-Identifier: MIT
"""CC-P400 review: the site binding of the Assistant Core gate.

Frappe is patched inside the adapter, so each case names exactly what the site holds: the installed
apps, the request, the method overrides and the DocType modules. FAC is not installed on the bench.
"""

import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from platform_core import hooks
from platform_core.ai import assistant_core_adapter as adapter
from platform_core.ai import assistant_core_gate as gate_rules

FAC = gate_rules.FAC_APP
FAC_DOCTYPE = "FAC Tool Configuration"
FAC_METHOD = f"{FAC}.api.fac_endpoint.handle_mcp"
# FAC v3.4.1 redirects Frappe's token method and, in this made-up case, one more method to its code.
OVERRIDES = {adapter.OAUTH_EXCHANGE_METHOD: f"{FAC}.api.oauth.get_token", "frappe.client.ping_fac": f"{FAC}.api.ping"}


def site_frappe(installed=(FAC,), conf=None):
	site = MagicMock()
	site.get_installed_apps.return_value = list(installed)
	site.conf = dict(conf or {})
	site.override_whitelisted_method.side_effect = lambda method: OVERRIDES.get(method, method)
	site.db.get_value.side_effect = lambda _doctype, name, _field: {FAC_DOCTYPE: "FAC Admin", "Note": "Desk"}.get(name)
	site.local.module_app = {"fac_admin": FAC, "desk": "frappe"}
	site.scrub = frappe.scrub
	site.DoesNotExistError = frappe.DoesNotExistError
	site.throw.side_effect = frappe.DoesNotExistError
	return site


class GuardTests(TestCase):
	def check(self, path, form=None, installed=(FAC,)):
		site = site_frappe(installed)
		site.local.request = SimpleNamespace(path=path)
		site.form_dict = frappe._dict(form or {})
		with patch.object(adapter, "frappe", site), patch.object(adapter, "access") as access:
			self.access = access
			access.principal.return_value = "user"
			access.GUEST = "Guest"
			adapter.guard_request()
		return access

	def test_hook_is_registered(self):
		self.assertIn("platform_core.ai.assistant_core_adapter.guard_request", hooks.auth_hooks)

	def test_every_way_to_a_fac_function_is_closed(self):
		for path, form in (
			(f"/api/method/{FAC_METHOD}", None),
			("/api/method/upload_file", {"method": FAC_METHOD}),
			("/api/method/frappe.handler.upload_file", {"method": f"{FAC}.api.x"}),
			("/api/method/frappe.model.mapper.make_mapped_doc", {"method": f"{FAC}.api.make"}),
			("/api/method/frappe.model.mapper.make_mapped_doc", {"args": json.dumps({"x": 1}), "nested": {"m": [FAC_METHOD]}}),
			("/", {"cmd": FAC_METHOD}),
			("/api/method/frappe.client.ping_fac", None),
			("/", {"cmd": "frappe.client.ping_fac"}),
			("/api/method/upload_file", {"method": "frappe.client.ping_fac"}),
		):
			with self.subTest(path=path, form=form), self.assertRaises(frappe.DoesNotExistError):
				self.check(path, form)

	def test_fac_doctype_records_and_methods_are_closed(self):
		for path, form in (
			(f"/api/v2/method/{FAC_DOCTYPE}/get_tools", None),
			(f"/api/resource/{FAC_DOCTYPE}", None),
			(f"/api/v1/resource/{FAC_DOCTYPE}/run_python_code", None),
			(f"/api/v2/document/{FAC_DOCTYPE}/run_python_code", None),
			(f"/api/v2/doctype/{FAC_DOCTYPE}/count", None),
			("/api/method/run_doc_method", {"dt": FAC_DOCTYPE, "dn": "x", "method": "save"}),
			("/api/method/run_doc_method", {"docs": json.dumps({"doctype": FAC_DOCTYPE}), "method": "save"}),
			("/api/method/frappe.client.get", {"doctype": FAC_DOCTYPE, "name": "x"}),
			("/api/method/frappe.desk.form.save.savedocs", {"doc": {"doctype": FAC_DOCTYPE}}),
		):
			with self.subTest(path=path, form=form), self.assertRaises(frappe.DoesNotExistError):
				self.check(path, form)

	def test_a_request_that_reaches_a_fac_record_or_cannot_be_resolved_is_closed(self):
		fac, note = {"doctype": FAC_DOCTYPE, "name": "x"}, {"doctype": "Note", "name": "x"}
		shapes = {
			"FAC record": (True, (fac, json.dumps(fac), [note, fac], json.dumps([note, fac]))),
			"unresolved": (True, ({"name": "x"}, "{not json", "FAC Settings", [note, "x"], [{"doctype": ["x"]}], 7)),
			"other record": (False, (note, json.dumps(note), [note], json.dumps([note]))),
		}
		paths = (
			("/api/method/", "frappe.client.insert_many"), ("/api/v1/method/", "frappe.client.bulk_update"),
			("/api/v2/method/", "run_doc_method"), ("/api/method/", "frappe.desk.form.save.savedocs"), ("/", ""),
		)
		for (prefix, method), field, (kind, (closed, values)) in (
			(path, field, shape) for path in paths for field in adapter.DOCUMENT_KEYS for shape in shapes.items()
		):
			for held in values:
				form = {field: held, **({"cmd": "run_doc_method"} if prefix == "/" else {})}
				with self.subTest(path=prefix + method, field=field, kind=kind, held=held):
					if closed:
						with self.assertRaises(frappe.DoesNotExistError):
							self.check(prefix + method, form)
					else:
						self.check(prefix + method, form).record_denial.assert_not_called()

	def test_a_v1_method_name_ends_at_its_first_slash(self):
		for prefix in ("/api/method/", "/api/v1/method/"):
			with self.subTest(prefix=prefix), self.assertRaises(frappe.DoesNotExistError):
				self.check(prefix + "frappe.client.ping_fac/any/thing")
		self.check("/api/v2/method/Note/get_title").record_denial.assert_not_called()

	def test_fac_pages_are_closed(self):
		for path in ("/copilot", "/copilot/", "/copilot.html", "/copilot/chat", "/.well-known/oauth-authorization-server"):
			with self.subTest(path=path), self.assertRaises(frappe.DoesNotExistError):
				self.check(path)

	def test_a_signed_in_denial_is_logged(self):
		with self.assertRaises(frappe.DoesNotExistError):
			self.check("/copilot")
		self.access.record_denial.assert_called_once_with("auth", "assistant_core_endpoint_closed")

	def test_token_method_and_other_requests_pass(self):
		for path, form in (
			(f"/api/method/{adapter.OAUTH_EXCHANGE_METHOD}", {"grant_type": "authorization_code"}),
			("/", {"cmd": adapter.OAUTH_EXCHANGE_METHOD}),
			("/api/method/frappe.client.get", {"doctype": "Note", "name": "x"}),
			("/api/v2/method/Note/get_title", None),
			("/copilot-guide", None),
			("/api/method/upload_file", {"method": "frappe.client.get"}),
		):
			with self.subTest(path=path):
				self.check(path, form).record_denial.assert_not_called()

	def test_without_fac_the_guard_changes_nothing(self):
		for path, form in ((f"/api/method/{FAC_METHOD}", None), ("/copilot.html", None), ("/", {"cmd": FAC_METHOD})):
			with self.subTest(path=path):
				access = self.check(path, form, installed=("frappe",))
				access.record_denial.assert_not_called()


class SettingTests(TestCase):
	def test_only_one_opens_the_gate(self):
		for gate_setting, expected in (
			(1, True), ("1", True), (True, True),
			(0, False), ("0", False), (False, False), (None, False), ("", False), ("true", False), (2, False), (1.0, False),
		):
			with self.subTest(gate_setting=gate_setting), patch.object(adapter, "frappe", site_frappe(conf={adapter.SETTING: gate_setting})):
				self.assertIs(adapter._enabled(), expected)


class FakeRegistry:
	def __init__(self, error=None):
		self.error = error

	def execute_tool(self, tool, arguments):
		if self.error:
			raise self.error
		return {"success": True, "data": {"tool": tool, **arguments}}


class SiteAssistantCoreTests(TestCase):
	def site(self, installed=(FAC,), rows=(), table=True, registry=None):
		site = site_frappe(installed)
		site.get_module.return_value = SimpleNamespace(__version__=gate_rules.FAC_VERSION)
		site.db.table_exists.return_value = table
		site.get_all.return_value = [frappe._dict(name=name, enabled=on) for name, on in rows]
		plugin_registry = SimpleNamespace(get_all_tools=lambda: {"get_document": None, "run_python_code": None})
		site.get_attr.side_effect = {
			adapter.PLUGIN_MANAGER_PATH: lambda: plugin_registry,
			adapter.REGISTRY_PATH: lambda: registry or FakeRegistry(),
		}.get
		return site

	def test_version_is_read_only_when_fac_is_installed(self):
		with patch.object(adapter, "frappe", self.site()):
			self.assertEqual(adapter.SiteAssistantCore().version(), gate_rules.FAC_VERSION)
		with patch.object(adapter, "frappe", self.site(installed=("frappe",))) as site:
			self.assertIsNone(adapter.SiteAssistantCore().version())
			site.get_module.assert_not_called()

	def test_a_tool_without_a_setting_row_counts_as_on(self):
		with patch.object(adapter, "frappe", self.site(rows=[("run_python_code", 0), ("send_email", 1)])):
			switches = adapter.SiteAssistantCore().tool_switches()
		self.assertEqual(switches, {"get_document": True, "run_python_code": False, "send_email": True})
		with patch.object(adapter, "frappe", self.site(table=False)) as site:
			self.assertEqual(adapter.SiteAssistantCore().tool_switches(), {"get_document": True, "run_python_code": True})
			site.get_all.assert_not_called()

	def test_run_returns_fac_answer_and_maps_its_refusal(self):
		with patch.object(adapter, "frappe", self.site()):
			answer = adapter.SiteAssistantCore().run("get_document", {"doctype": "Note", "name": "x"})
		self.assertEqual(answer["data"], {"tool": "get_document", "doctype": "Note", "name": "x"})
		for error in (PermissionError("no"), ValueError("off")):
			with self.subTest(error=error), patch.object(adapter, "frappe", self.site(registry=FakeRegistry(error))):
				with self.assertRaises(gate_rules.GateDenied) as denial:
					adapter.SiteAssistantCore().run("get_document", {})
				self.assertEqual(denial.exception.code, "upstream_refused")


class ApplySettingsTests(SiteAssistantCoreTests):
	def test_hooks_run_after_install_and_migration(self):
		self.assertIn("platform_core.ai.assistant_core_adapter.apply_settings", hooks.after_app_install)
		self.assertIn("platform_core.ai.assistant_core_adapter.apply_settings", hooks.after_migrate)

	def test_every_tool_outside_the_read_tools_is_switched_off(self):
		site = self.site(rows=[("run_python_code", 1), ("get_document", 1)])
		site.db.exists.side_effect = lambda _doctype, name: name == "run_python_code"
		with patch.object(adapter, "frappe", site):
			adapter.apply_settings(FAC)
		site.db.set_value.assert_called_once_with(adapter.TOOL_SETTING_DOCTYPE, "run_python_code", "enabled", 0)
		inserted = sorted(call.kwargs["tool_name"] for call in site.get_doc.call_args_list)
		self.assertEqual(inserted, sorted(gate_rules.CLOSED_TOOLS - {"run_python_code"}))
		self.assertTrue(all(call.kwargs["enabled"] == 0 for call in site.get_doc.call_args_list))
		self.assertNotIn("get_document", inserted)
		site.cache.delete_value.assert_called_once_with("fac_tool_registry_configs")

	def test_nothing_changes_for_another_app_or_without_fac(self):
		for app_name, installed, table in (("raven", (FAC,), True), (None, ("frappe",), True), (FAC, (FAC,), False)):
			site = self.site(installed=installed, table=table)
			with self.subTest(app_name=app_name, installed=installed, table=table), patch.object(adapter, "frappe", site):
				adapter.apply_settings(app_name)
				site.db.set_value.assert_not_called()
				site.get_doc.assert_not_called()
				site.cache.delete_value.assert_not_called()
