# SPDX-License-Identifier: MIT
"""CC-176: a service account runs only the operations in its allowlist.

Expected behaviour comes from task CC-176:

- CC-176-A: a read-only key lists records. The list read succeeds.
- CC-176-B: the same kind of key tries to delete a record. The record is not deleted.

The tests take the auth hook from the `auth_hooks` list in `hooks.py`, where Frappe calls it
after the API key names the user. The request is a real Frappe REST request built by Werkzeug
and routed by Frappe's own API URL map.

The record store is a stand-in for one site's database. It runs the operation only when the hook
lets the request through, the same way Frappe dispatches after `validate_auth`. No real key,
outside server or customer data is used.

Each example has its own trial area: its own site name, service account, settings and store.
"""

import ast
import importlib
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

HOOKS_FILE = Path(__file__).resolve().parents[1] / "hooks.py"
HOOK_NAME = "platform_core.access.service_scope.check_request"


def _registered_auth_hooks() -> list[str]:
	tree = ast.parse(HOOKS_FILE.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "auth_hooks" for t in node.targets):
			return ast.literal_eval(node.value)
	return []


def _load(dotted: str):
	module_name, _separator, attribute = dotted.rpartition(".")
	return getattr(importlib.import_module(module_name), attribute)


class _SiteStore:
	"""One site's ToDo table. Only the operations reached after the auth hook touch it."""

	def __init__(self, names: tuple[str, ...]):
		self.rows = {name: {"name": name, "description": f"Sample task {name}"} for name in names}

	def run(self, method: str, path: str) -> object:
		# /api/resource/<doctype>[/<name>] and /api/v2/document/<doctype>[/<name>]
		parts = path.strip("/").split("/")
		record = parts[parts.index("resource" if "resource" in parts else "document") + 1 :]
		if method == "GET" and record == ["ToDo"]:
			return sorted(self.rows)
		if method == "DELETE" and len(record) == 2 and record[0] == "ToDo":
			self.rows.pop(record[1])
			return "ok"
		raise AssertionError(f"Unexpected request {method} {path}")


class _TrialArea(unittest.TestCase):
	"""A separate site, service account and store for one example."""

	site: str
	account: str
	operations: tuple[str, ...]
	records: tuple[str, ...]

	def setUp(self):
		self.store = _SiteStore(self.records)
		self.settings = {
			"service_account_scopes": {self.account: {"site": self.site, "operations": list(self.operations)}}
		}

	def serve(self, method: str, path: str, *, site: str | None = None, form: dict | None = None) -> object:
		"""Run the registered auth hooks of this task, then the operation, like Frappe does."""
		names = [name for name in _registered_auth_hooks() if name == HOOK_NAME]
		self.assertEqual(names, [HOOK_NAME], "The service account check must be in auth_hooks.")
		environ = EnvironBuilder(
			path=path,
			method=method,
			headers={"Authorization": "token sample-key:sample-secret"},
		).get_environ()
		local = {
			"request": Request(environ),
			"site": site or self.site,
			"conf": frappe._dict(self.settings),
			"form_dict": frappe._dict(form or {}),
			"session": frappe._dict(user=self.account),
			"lang": "en",
		}
		# A bench test already has these. A test without a site gets empty ones.
		for name, empty in (("flags", frappe._dict), ("message_log", list)):
			if not hasattr(frappe.local, name):
				local[name] = empty()
		# The refusal text is translated. A test without a site database has no translation table.
		with (
			patch.multiple(frappe.local, create=True, **local),
			patch("frappe.translate.get_all_translations", return_value={}),
		):
			for name in names:
				_load(name)()
			return self.store.run(method, path)


class CC176ReadOnlyKeyListTest(_TrialArea):
	site = "cc176-a.example.test"
	account = "cc176-read-only@example.test"
	operations = ("ToDo:read",)
	records = ("TD-A-1", "TD-A-2")

	def test_cc_176_a_read_only_key_lists_records(self):
		self.assertEqual(self.serve("GET", "/api/resource/ToDo"), ["TD-A-1", "TD-A-2"])

	def test_entry_of_another_site_opens_nothing(self):
		with self.assertRaises(frappe.PermissionError):
			self.serve("GET", "/api/resource/ToDo", site="cc176-other.example.test")

	def test_v2_list_uses_the_same_operation_code(self):
		self.assertEqual(self.serve("GET", "/api/v2/document/ToDo"), ["TD-A-1", "TD-A-2"])


class CC176SameKeyDeleteTest(_TrialArea):
	site = "cc176-b.example.test"
	account = "cc176-same-key@example.test"
	operations = ("ToDo:read",)
	records = ("TD-B-1", "TD-B-2")

	def test_cc_176_b_same_key_delete_does_not_happen(self):
		with self.assertRaises(frappe.PermissionError):
			self.serve("DELETE", "/api/resource/ToDo/TD-B-1")
		self.assertEqual(sorted(self.store.rows), ["TD-B-1", "TD-B-2"])

	def test_delete_through_a_method_call_is_refused(self):
		with patch.object(frappe, "override_whitelisted_method", side_effect=lambda method: method):
			with self.assertRaises(frappe.PermissionError):
				self.serve("POST", "/api/method/frappe.client.delete")
		self.assertEqual(sorted(self.store.rows), ["TD-B-1", "TD-B-2"])

	def test_read_request_that_runs_a_document_method_is_refused(self):
		# Frappe's read_doc hands a request with run_method to execute_doc_method.
		with self.assertRaises(frappe.PermissionError):
			self.serve("GET", "/api/resource/ToDo/TD-B-1", form={"run_method": "close"})
		self.assertEqual(sorted(self.store.rows), ["TD-B-1", "TD-B-2"])

	def test_list_that_expands_linked_records_is_refused(self):
		for field in ("expand", "expand_links"):
			with self.subTest(field=field), self.assertRaises(frappe.PermissionError):
				self.serve("GET", "/api/resource/ToDo", form={field: "1"})

	def test_cmd_field_is_checked_instead_of_the_path(self):
		with patch.object(frappe, "override_whitelisted_method", side_effect=lambda method: method):
			with self.assertRaises(frappe.PermissionError):
				self.serve("GET", "/api/resource/ToDo", form={"cmd": "frappe.client.delete"})

	def test_other_doctype_read_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.serve("GET", "/api/resource/User")


class CC176DispatchMethodTest(_TrialArea):
	site = "cc176-c.example.test"
	account = "cc176-dispatch@example.test"
	operations = ("upload_file", "frappe.handler.upload_file", "run_doc_method")
	records = ("TD-C-1",)

	def test_listed_dispatch_method_still_opens_nothing(self):
		with patch.object(frappe, "override_whitelisted_method", side_effect=lambda method: method):
			for path in ("/api/method/upload_file", "/api/method/run_doc_method"):
				with self.subTest(path=path), self.assertRaises(frappe.PermissionError):
					self.serve("POST", path)


class ServiceAccountScopeRulesTest(unittest.TestCase):
	def setUp(self):
		from platform_core.access.service_scope import ServiceAccountScope

		self.scope_class = ServiceAccountScope

	def test_unlisted_user_is_not_covered(self):
		scope = self.scope_class("s.example.test", {"svc@example.test": {"site": "s.example.test"}})
		self.assertFalse(scope.covers("person@example.test"))

	def test_malformed_entry_allows_nothing(self):
		for entry in (
			None,
			"ToDo:read",
			{"site": "s.example.test", "operations": "ToDo:read"},
			{"operations": ["ToDo:read"]},
		):
			scope = self.scope_class("s.example.test", {"svc@example.test": entry})
			self.assertTrue(scope.covers("svc@example.test"))
			self.assertFalse(scope.allows("svc@example.test", "ToDo:read"), entry)


if __name__ == "__main__":
	unittest.main()
