# SPDX-License-Identifier: MIT
"""CC-P400 review: the site binding of the Assistant Core gate.

Frappe is patched inside the adapter, so each case names exactly what the site holds: the installed
apps, the request, the method overrides and the DocType modules. FAC is not installed on the bench.
"""

import importlib
import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from platform_core import hooks
from platform_core.access import api as access_api
from platform_core.ai import assistant_core_adapter as adapter
from platform_core.ai import assistant_core_gate as gate_rules

FAC = gate_rules.FAC_APP
FAC_DOCTYPE = "FAC Tool Configuration"
AUDIT_DOCTYPE = "Assistant Audit Log"
GUARD = "platform_core.ai.assistant_core_adapter.guard_document"
# The record rule lives in `platform_core.access`. The AI layer reaches it only through `access.api`.
RECORDS = "platform_core.access.assistant_core_records"
RUN_FLAG = access_api.ASSISTANT_CORE_RUN_FLAG
FAC_METHOD = f"{FAC}.api.fac_endpoint.handle_mcp"
# FAC v3.4.1 redirects Frappe's token method and, in this made-up case, one more method to its code.
OVERRIDES = {adapter.OAUTH_EXCHANGE_METHOD: f"{FAC}.api.oauth.get_token", "frappe.client.ping_fac": f"{FAC}.api.ping"}


def site_frappe(installed=(FAC,), conf=None):
	site = MagicMock()
	site.get_installed_apps.return_value = list(installed)
	site.conf = dict(conf or {})
	site.override_whitelisted_method.side_effect = lambda method: OVERRIDES.get(method, method)
	site.get_module_list.side_effect = lambda app: ["FAC Admin"] if app == FAC else ["Desk"]
	# FAC's only module holds one DocType on this made-up site.
	site.get_all.side_effect = lambda doctype, **query: [FAC_DOCTYPE] if query["filters"]["module"][1] == ["FAC Admin"] else []
	site.flags = frappe._dict()
	site.session.user = "user@example.test"
	site.DoesNotExistError = frappe.DoesNotExistError
	site.throw.side_effect = frappe.DoesNotExistError
	return site


def bound_hook(path):
	"""The function a hook path names, as Frappe resolves it without the installed-app check."""
	module, _dot, name = path.rpartition(".")
	return getattr(importlib.import_module(module), name)


@contextmanager
def on_site(site):
	"""The adapter and the record rule see the same made-up site."""
	with patch.object(adapter, "frappe", site), patch(RECORDS + ".frappe", site):
		yield site


class GuardTests(TestCase):
	def check(self, path, form=None, installed=(FAC,)):
		site = site_frappe(installed)
		site.local.request = SimpleNamespace(path=path)
		site.form_dict = frappe._dict(form or {})
		with on_site(site), patch.object(adapter, "access") as access:
			self.access = access
			access.principal.return_value = "user"
			access.GUEST = "Guest"
			adapter.guard_request()
		return access

	def test_hook_is_registered(self):
		self.assertIn("platform_core.ai.assistant_core_adapter.guard_request", hooks.auth_hooks)
		self.assertEqual(access_api.ASSISTANT_CORE_APP, FAC)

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

	def test_closed_and_passing_requests_share_one_table(self):
		bulk = json.dumps({"doctype": "Bulk Update", "document_type": FAC_DOCTYPE, "field": "enabled", "update_value": "1"})
		filters = json.dumps({"company": "A", "from_date": "2026-01-01"})
		for closed, path, form in (
			(True, "/api/method/run_doc_method", {"method": "bulk_update", "docs": bulk}),
			(True, "/", {"cmd": "run_doc_method", "method": "bulk_update", "docs": bulk}),
			(True, "/api/method/frappe.desk.doctype.tag.tag.add_tags", {"tags": '["a"]', "dt": FAC_DOCTYPE, "docs": '["x"]'}),
			(True, "/api/method/frappe.www.printview.get_html_and_style", {"doc": FAC_DOCTYPE, "name": "x"}),
			(True, "/api/method/frappe.client.insert_many", {"docs": json.dumps([{"name": "x"}])}),
			(True, "/", {"cmd": "frappe.desk.form.save.savedocs", "doc": "{not json"}),
			(False, "/api/method/frappe.desk.doctype.tag.tag.add_tags", {"tags": '["a"]', "dt": "Note", "docs": '["n1", "n2"]'}),
			(False, "/api/method/frappe.www.printview.get_html_and_style", {"doc": "Note", "name": "x", "print_format": "Standard"}),
			(False, "/api/method/frappe.utils.print_format.render_letterhead_for_print", {"letterhead": "Std", "doc": filters}),
		):
			with self.subTest(path=path, form=form):
				if closed:
					with self.assertRaises(frappe.DoesNotExistError):
						self.check(path, form)
				else:
					self.check(path, form).record_denial.assert_not_called()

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


class RecordTests(TestCase):
	"""FAC records are closed in the record hooks, whatever shape the request has."""

	def site(self, user="user@example.test", request=True, **flags):
		site = site_frappe()
		site.session.user = user
		site.local.request = SimpleNamespace(path="/") if request else None
		site.flags = frappe._dict(flags)
		return site

	def test_every_operation_on_a_fac_record_is_refused_for_a_user(self):
		has_permission = bound_hook(hooks.has_permission["*"])
		query_conditions = bound_hook(hooks.permission_query_conditions["*"])
		with on_site(self.site()), patch("platform_core.access.raven_access.record_closed", return_value=False):
			for ptype in ("read", "write", "create", "delete", "select"):
				with self.subTest(ptype=ptype):
					self.assertIs(has_permission(SimpleNamespace(doctype=FAC_DOCTYPE), ptype, "user@example.test"), False)
			# The list hook answers with a condition no row meets.
			self.assertEqual(str(query_conditions("user@example.test", FAC_DOCTYPE)), "1=0")
			self.assertFalse(access_api.assistant_core_record_closed("Note", "user@example.test"))

	def test_document_events_close_fac_writes(self):
		for event in ("before_validate", "before_cancel", "before_update_after_submit", "before_rename", "on_trash"):
			with self.subTest(event=event):
				self.assertIn("platform_core.ai.assistant_core_adapter.guard_document", hooks.doc_events["*"][event])
		for site in (self.site(), self.site(user="Administrator"), self.site(user="Guest", request=False)):
			with self.subTest(user=site.session.user), on_site(site), patch.object(adapter, "access"):
				with self.assertRaises(frappe.DoesNotExistError):
					adapter.guard_document(SimpleNamespace(doctype=FAC_DOCTYPE))
				adapter.guard_document(SimpleNamespace(doctype="Note"))

	def test_every_bound_event_gets_frappes_real_arguments(self):
		# Frappe calls a hook as f(doc, method, *args) (frappe/model/document.py:1987). A rename adds the
		# old name, the new name and the merge switch (frappe/model/rename_doc.py:74 and :156).
		arguments = {"before_rename": ("eski", "yeni", False)}
		bound = [event for event, paths in hooks.doc_events["*"].items() if GUARD in paths]
		self.assertIn("before_rename", bound)
		for event in bound:
			with self.subTest(event=event), on_site(self.site()), patch.object(adapter, "access"):
				guard = bound_hook(GUARD)
				guard(SimpleNamespace(doctype="Note"), event, *arguments.get(event, ()))
				with self.assertRaises(frappe.DoesNotExistError):
					guard(SimpleNamespace(doctype=FAC_DOCTYPE), event, *arguments.get(event, ()))

	def test_install_migration_and_system_work_keep_running(self):
		for site in (
			self.site(user="Administrator", request=False),
			self.site(in_install=True),
			self.site(in_migrate=True),
			self.site(in_patch=True),
			self.site(**{RUN_FLAG: True}),
		):
			with self.subTest(user=site.session.user, flags=dict(site.flags)), on_site(site):
				adapter.guard_document(SimpleNamespace(doctype=FAC_DOCTYPE))
				self.assertFalse(access_api.assistant_core_record_closed(FAC_DOCTYPE, site.session.user))
		with on_site(site_frappe(installed=("frappe",))):
			self.assertFalse(access_api.assistant_core_record_closed(FAC_DOCTYPE, "user@example.test"))


class SettingTests(TestCase):
	def test_only_one_opens_the_gate(self):
		for gate_setting, expected in (
			(1, True), ("1", True), (True, True),
			(0, False), ("0", False), (False, False), (None, False), ("", False), ("true", False), (2, False), (1.0, False),
		):
			with self.subTest(gate_setting=gate_setting), on_site(site_frappe(conf={adapter.SETTING: gate_setting})):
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
		site.get_all.side_effect = None
		site.get_all.return_value = [frappe._dict(name=name, enabled=on) for name, on in rows]
		plugin_registry = SimpleNamespace(get_all_tools=lambda: {"get_document": None, "run_python_code": None})
		site.get_attr.side_effect = {
			adapter.PLUGIN_MANAGER_PATH: lambda: plugin_registry,
			adapter.REGISTRY_PATH: lambda: registry or FakeRegistry(),
		}.get
		return site

	def test_version_is_read_only_when_fac_is_installed(self):
		with on_site(self.site()):
			self.assertEqual(adapter.SiteAssistantCore().version(), gate_rules.FAC_VERSION)
		with on_site(self.site(installed=("frappe",))) as site:
			self.assertIsNone(adapter.SiteAssistantCore().version())
			site.get_module.assert_not_called()

	def test_a_tool_without_a_setting_row_counts_as_on(self):
		with on_site(self.site(rows=[("run_python_code", 0), ("send_email", 1)])):
			switches = adapter.SiteAssistantCore().tool_switches()
		self.assertEqual(switches, {"get_document": True, "run_python_code": False, "send_email": True})
		with on_site(self.site(table=False)) as site:
			self.assertEqual(adapter.SiteAssistantCore().tool_switches(), {"get_document": True, "run_python_code": True})
			site.get_all.assert_not_called()

	def test_fac_runs_the_read_tool_as_system_work(self):
		seen = []
		registry = SimpleNamespace(execute_tool=lambda tool, arguments: seen.append(dict(site.flags)) or {"data": {}})
		site = self.site(registry=registry)
		site.flags = frappe._dict()
		with on_site(site):
			adapter.SiteAssistantCore().run("get_document", {})
		self.assertEqual(seen, [{RUN_FLAG: True}])
		self.assertFalse(site.flags.get(RUN_FLAG))

	def test_fac_writes_its_own_audit_row_while_the_gate_reads(self):
		# FAC 3.4.1: `execute_tool` runs `_safe_execute`, whose `log_execution` inserts an "Assistant Audit
		# Log" row with ignore_permissions (core/tool_registry.py:288, core/base_tool.py:605 and
		# utils/audit_trail.py:124). The row is a FAC record, so only `guard_document` sees its insert.
		audit_row, written = SimpleNamespace(doctype=AUDIT_DOCTYPE), []

		def execute_tool(tool, arguments):
			bound_hook(GUARD)(audit_row, "before_validate")
			written.append(audit_row)
			return {"success": True, "data": {}}

		site = self.site(registry=SimpleNamespace(execute_tool=execute_tool))
		site.flags = frappe._dict()
		site.get_all.side_effect = lambda doctype, **query: [AUDIT_DOCTYPE]
		with on_site(site), patch.object(adapter, "access"):
			adapter.SiteAssistantCore().run("get_document", {"doctype": "Note", "name": "x"})
			self.assertEqual(written, [audit_row])
			with self.assertRaises(frappe.DoesNotExistError):
				execute_tool("get_document", {})

	def test_run_returns_fac_answer_and_maps_its_refusal(self):
		with on_site(self.site()):
			answer = adapter.SiteAssistantCore().run("get_document", {"doctype": "Note", "name": "x"})
		self.assertEqual(answer["data"], {"tool": "get_document", "doctype": "Note", "name": "x"})
		for error in (PermissionError("no"), ValueError("off")):
			with self.subTest(error=error), on_site(self.site(registry=FakeRegistry(error))):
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
		with on_site(site):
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
			with self.subTest(app_name=app_name, installed=installed, table=table), on_site(site):
				adapter.apply_settings(app_name)
				site.db.set_value.assert_not_called()
				site.get_doc.assert_not_called()
				site.cache.delete_value.assert_not_called()
