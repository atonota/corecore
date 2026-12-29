# SPDX-License-Identifier: MIT
"""CC-P434 acceptance tests: Insights obeys the company, record and field permissions of Corecore.

Insights v3.52.2 is a separate app of the trial site (docs/decisions/0050-insights-trial.md). Each test
opens an isolated "cc-p434" trial site with Insights installed and two invented members with
different rights. Members are Website Users, as idpass provisions them.

- CC-P434-A: two users open the same dashboard. Each sees only the rows they may read.
- CC-P434-B: a hidden field is about to be added to a dashboard. The field is not in the list.
- CC-P434-C: a user wants to write SQL. The request is refused.

The tests call the product where Frappe calls it: the `auth_hooks`, `doc_events` and
`website_user_method_checks` entries read from `hooks.py`, and the Website User method guard
(`native_metadata.website_method_allowed`). Insights is an in-memory stand-in that reads rows and
columns the way v3.52.2 does: rows through `frappe.get_list` (the Corecore list rule), columns through
the permission level (the Corecore field level), and the rows of a "run as owner" chart as its owner.
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ADAPTER = "platform_core.access.insights_access"
NORTH = "selin@cc-p434-north.example.test"
SOUTH = "kerem@cc-p434-south.example.test"
OUTSIDER = "eda@cc-p434-other.example.test"
# Invented sales orders of one company site. Each member may read one branch (a Corecore record rule).
ORDERS = [
	{"name": "SO-0001", "branch": "North", "amount": 120, "margin": 30},
	{"name": "SO-0002", "branch": "South", "amount": 340, "margin": 85},
	{"name": "SO-0003", "branch": "North", "amount": 75, "margin": 12},
]
# `margin` is hidden: the Corecore field level puts it on permission level 1, which no member holds.
FIELD_LEVELS = {"name": 0, "branch": 0, "amount": 0, "margin": 1}


def _hook_values() -> dict:
	"""The module-level values of `hooks.py`, as Frappe reads them."""
	tree = ast.parse((PACKAGE / "hooks.py").read_text())
	values = {}
	for node in tree.body:
		if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
			try:
				values[node.targets[0].id] = ast.literal_eval(node.value)
			except ValueError:
				continue
	return values


def _named(module: str, name: str):
	function = lambda *args, **kwargs: None  # noqa: E731
	function.__module__, function.__name__, function.__qualname__ = module, name, name
	return function


GET_COLUMNS = _named("insights.api.data_sources", "get_table_columns")
GET_LIST = _named("frappe.client", "get_list")


class Site:
	"""One isolated "cc-p434" trial site: members, branch rights, roles and Insights records."""

	def __init__(self) -> None:
		self.members = {NORTH: "North", SOUTH: "South"}
		self.roles = {NORTH: ["Insights User"], SOUTH: ["Insights User"], OUTSIDER: ["Insights User"]}
		self.role_desk_access = {"Insights User": 1, "Insights Admin": 1}
		self.charts: dict[str, dict] = {}
		self.field_levels = {NORTH: {0}, SOUTH: {0}}


class Harness:
	def __init__(self) -> None:
		self.site = Site()
		# The core allowlist names no Insights method and imports the whole API, so it is left out.
		self.hook_values = {**_hook_values(), "website_user_allowed_methods": []}
		self.frappe = self._frappe()

	def _frappe(self) -> types.ModuleType:
		site, declared = self.site, self.hook_values

		def throw(message, exc=None, *args, **kwargs):
			raise (exc or frappe.ValidationError)(message)

		def get_attr(dotted):
			module, name = dotted.rsplit(".", 1)
			return getattr(importlib.import_module(module), name)

		frappe = types.ModuleType("frappe")
		frappe.__path__ = []
		frappe.ValidationError = type("ValidationError", (ValueError,), {})
		frappe.PermissionError = type("PermissionError", (PermissionError,), {"http_status_code": 403})
		frappe.DoesNotExistError = type("DoesNotExistError", (LookupError,), {})
		frappe.throw = throw
		frappe.session = SimpleNamespace(user="Guest")
		frappe.local = SimpleNamespace(request=None)
		frappe.form_dict = {}
		frappe.get_roles = lambda user=None: ["Guest", *site.roles.get(user or frappe.session.user, [])]
		frappe._ = lambda text, *args, **kwargs: text
		frappe.__dict__.update({"get_hooks": lambda name: list(declared.get(name) or [])})
		frappe.get_attr = get_attr
		frappe.override_whitelisted_method = lambda method: method
		frappe.get_installed_apps = lambda: ["frappe", "platform_core", "insights"]
		frappe.db = SimpleNamespace(exists=lambda doctype, name=None: name in site.role_desk_access)

		def get_doc(doctype, name):
			role = SimpleNamespace(name=name, desk_access=site.role_desk_access[name])
			role.save = lambda: site.role_desk_access.__setitem__(name, role.desk_access)
			return role

		frappe.get_doc = get_doc
		return frappe

	def modules(self) -> dict:
		"""The stand-in modules the product imports, Frappe's request routing kept out."""
		identity = types.ModuleType("platform_core.identity.api")
		identity.is_site_member = lambda user: user in self.site.members
		stub = lambda name, **values: SimpleNamespace(**values)  # noqa: E731
		return {
			"frappe": self.frappe,
			"frappe.api": stub("frappe.api", API_URL_MAP=None, v1=SimpleNamespace(handle_rpc_call=None),
				v2=SimpleNamespace(handle_rpc_call=None, logout=None, get_meta=None)),
			"frappe.core": stub("c"), "frappe.core.doctype": stub("d"), "frappe.core.doctype.server_script": stub("s"),
			"frappe.core.doctype.server_script.server_script_utils": stub("u", get_server_script_map=dict),
			"frappe.handler": stub("h", get_attr=None, logout=None),
			"frappe.modules": stub("m"), "frappe.modules.utils": stub("mu", load_doctype_module=None),
			"frappe.permissions": stub("p", is_system_user=lambda: False),
			"werkzeug": stub("w"), "werkzeug.exceptions": stub("we", HTTPException=Exception),
			"platform_core.site_guard": stub("sg", verify_current_request=lambda **kwargs: None),
			"platform_core.identity.api": identity,
		}

	# The Frappe call sites.
	def request(self, user: str, path: str, form: dict) -> None:
		"""One HTTP request after sign-in: every `auth_hooks` entry of this task, in order."""
		self.frappe.session.user = user
		self.frappe.local.request = SimpleNamespace(path=path, method="POST")
		self.frappe.form_dict = {key: json.dumps(field) if isinstance(field, (dict, list)) else field
			for key, field in form.items()}
		for entry in self.frappe.get_hooks("auth_hooks"):
			if entry.startswith("platform_core.access.insights_access."):
				self.frappe.get_attr(entry)()

	def save(self, doctype: str, doc: dict) -> None:
		"""A record save: the `validate` entries of `doc_events` for the document type."""
		record = SimpleNamespace(doctype=doctype, get=doc.get)
		entries = (self.hook_values["doc_events"].get(doctype) or {}).get("validate") or []
		for entry in [entries] if isinstance(entries, str) else entries:
			self.frappe.get_attr(entry)(record, "validate")
		if doctype == "Insights Chart v3":
			self.site.charts[doc["name"]] = doc

	# Insights v3.52.2, as an in-memory stand-in.
	def chart_rows(self, chart: str, reader: str) -> list[str]:
		"""`permission_user.get_permission_user`: a "run as owner" chart reads with its owner's rights."""
		doc = self.site.charts[chart]
		user = doc["owner"] if doc.get("run_as_owner") else reader
		branch = self.site.members.get(user)  # `frappe.get_list` adds the Corecore list rule.
		return [row["name"] for row in ORDERS if row["branch"] == branch]

	def table_columns(self, user: str) -> list[str]:
		"""`get_permitted_columns_for_table`: `get_permitted_fields` keeps the levels the user holds."""
		held = self.site.field_levels.get(user, set())
		return [field for field, level in FIELD_LEVELS.items() if level in held]

	def method_allowed(self, user: str, target, form: dict) -> bool:
		self.frappe.session.user = user
		self.frappe.form_dict = form
		return importlib.import_module("platform_core.shell.native_metadata").website_method_allowed(target)


class InsightsTrialTest(unittest.TestCase):
	def setUp(self) -> None:
		self.harness = Harness()
		patcher = patch.dict(sys.modules, self.harness.modules())
		patcher.start()
		self.addCleanup(patcher.stop)
		for name in (ADAPTER, "platform_core.shell.native_metadata"):
			sys.modules.pop(name, None)
		self.adapter = importlib.import_module(ADAPTER)
		self.harness.save("Insights Chart v3", {"name": "orders-by-branch", "owner": NORTH, "visibility": "Everyone"})

	def test_a_two_users_see_only_their_rows_on_the_same_dashboard(self) -> None:
		self.assertEqual(self.harness.chart_rows("orders-by-branch", NORTH), ["SO-0001", "SO-0003"])
		self.assertEqual(self.harness.chart_rows("orders-by-branch", SOUTH), ["SO-0002"])
		# The owner tries to share the North rows: the chart would run with the owner's rights.
		for change in ({"run_as_owner": 1}, {"visibility": "Public", "run_as_owner": 1}):
			with self.subTest(change=change), self.assertRaises(self.harness.frappe.PermissionError):
				self.harness.save("Insights Chart v3", {"name": "orders-by-branch", "owner": NORTH, **change})
		self.assertEqual(self.harness.chart_rows("orders-by-branch", SOUTH), ["SO-0002"])
		with self.assertRaises(self.harness.frappe.PermissionError):
			self.harness.save("Insights Dashboard v3", {"name": "sales", "visibility": "Public"})
		# An outside database has no Corecore rule, so only the site database is a source.
		with self.assertRaises(self.harness.frappe.PermissionError):
			self.harness.save("Insights Data Source v3", {"name": "other-db", "is_site_db": 0})
		self.harness.save("Insights Data Source v3", {"name": "Site DB", "is_site_db": 1})

	def test_b_hidden_field_is_not_in_the_column_list(self) -> None:
		form = {"data_source": "Site DB", "table_name": "tabSales Order"}
		# The member reaches the Insights list with the panel session, as a Website User.
		self.assertTrue(self.harness.method_allowed(NORTH, GET_COLUMNS, form))
		self.assertNotIn("margin", self.harness.table_columns(NORTH))
		self.assertEqual(self.harness.table_columns(NORTH), ["name", "branch", "amount"])
		self.assertTrue(self.harness.method_allowed(SOUTH, GET_LIST, {"doctype": "Insights Chart v3"}))
		# A generic method on a core type, and any user without a membership, stay closed.
		self.assertFalse(self.harness.method_allowed(NORTH, GET_LIST, {"doctype": "User"}))
		self.assertFalse(self.harness.method_allowed(OUTSIDER, GET_COLUMNS, form))
		# The Insights roles lose Desk access, so idpass may give them to Website Users.
		self.adapter.apply_settings("insights")
		self.assertEqual(self.harness.site.role_desk_access, {"Insights User": 0, "Insights Admin": 0})

	def test_c_written_sql_is_refused(self) -> None:
		refused = self.adapter.SqlRefusedError
		native = {"doctype": "Insights Query v3", "name": "q1", "is_native_query": 1,
			"operations": [{"type": "sql", "raw_sql": "select margin from `tabSales Order`"}]}
		attempts = [
			("/api/method/run_doc_method", {"docs": native, "method": "execute"}),
			("/api/method/insights.api.workbooks.import_workbook", {"workbook": {"queries": [native]}}),
			("/api/method/frappe.client.save", {"doc": {"doctype": "Insights Query v3", "operations": [
				{"type": "mutate", "expression": {"expression": "q.sql('select 1')"}}]}}),
			("/api/resource/Insights Query v3/q1", {"operations": [{"type": "code", "code": "frappe.db.sql('x')"}]}),
		]
		for path, form in attempts:
			for user in (NORTH, "Administrator"):
				with self.subTest(path=path, user=user), self.assertRaises(refused):
					self.harness.request(user, path, form)
		with self.assertRaises(refused):
			self.harness.save("Insights Query v3", native)
		# A builder query without SQL runs and saves.
		builder = {"doctype": "Insights Query v3", "operations": [
			{"type": "source", "table": {"table_name": "tabSales Order"}},
			{"type": "mutate", "expression": {"expression": "q.amount * 2"}}]}
		self.harness.request(NORTH, "/api/method/run_doc_method", {"docs": builder, "method": "execute"})
		self.harness.save("Insights Query v3", builder)


if __name__ == "__main__":
	unittest.main()
