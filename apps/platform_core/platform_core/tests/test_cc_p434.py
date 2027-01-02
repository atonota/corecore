# SPDX-License-Identifier: MIT
"""CC-P434 acceptance tests of the Insights adapter, at the places Frappe calls it.

Insights v3.52.2 is a separate app of the trial site (docs/decisions/0052-insights-trial.md). These
tests read the `auth_hooks`, `doc_events` and `website_user_method_checks` entries from `hooks.py` and
call them as Frappe does, with the Frappe request routing (`native_metadata.resolve_request_target`).
Frappe itself is a stand-in here. The rows and columns a member reads through the real Insights are
checked by `test_cc_p434_site.py` on a bench site (`not_run` here because bench, MariaDB and Docker
are absent, so live site output is not proven yet).

- CC-P434-A: no chart, dashboard, data source or alert shows one user's rows to another.
- CC-P434-B: a member reaches Insights with the panel session, and only Insights types.
- CC-P434-C: a user wants to write SQL. The request is refused.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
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
GET = _named("frappe.client", "get")
GET_LIST = _named("frappe.client", "get_list")
GET_COUNT = _named("frappe.client", "get_count")
GET_VALUE = _named("frappe.client", "get_value")
RUN_DOC_METHOD = _named("frappe.handler", "run_doc_method")
# Frappe 16 `api/v2.py:311-315` routes `/api/v2/method/run_doc_method` to a lambda.
V2_RUN_DOC_METHOD = _named("frappe.api.v2", "<lambda>")
UPLOAD = _named("frappe.handler", "upload_file")
SAVE = _named("frappe.client", "save")
SET_VALUE = _named("frappe.client", "set_value")
DELETE = _named("frappe.client", "delete")
V1_RPC, V2_RPC = _named("frappe.api.v1", "handle_rpc_call"), _named("frappe.api.v2", "handle_rpc_call")
QUERY, CHART, SOURCE, ALERT = "Insights Query v3", "Insights Chart v3", "Insights Data Source v3", "Insights Alert"
DASHBOARD, TABLE, TEAM = "Insights Dashboard v3", "Insights Table v3", "Insights Team"
IMPORT_JOB = "Insights Table Import Job"
BUILDER = json.dumps([{"type": "source", "table": {"type": "table", "data_source": "Site DB", "table_name": "tabSales Order"}}])
NATIVE = {"doctype": "Insights Query v3", "name": "q1", "is_native_query": 1,
	"operations": [{"type": "sql", "raw_sql": "select margin from `tabSales Order`"}]}


class Routes:
	"""`frappe.api.API_URL_MAP` for the method paths of Frappe 16."""

	def bind_to_environ(self, environ):
		return SimpleNamespace(match=lambda: self.match(environ["PATH_INFO"]))

	@staticmethod
	def match(path: str):
		if path == "/api/v2/method/run_doc_method":
			return V2_RUN_DOC_METHOD, {}
		if path == "/api/v2/method/upload_file":
			return UPLOAD, {}
		for prefix in ("/api/method/", "/api/v1/method/"):
			if path.startswith(prefix):
				return V1_RPC, {"method": path[len(prefix) :]}
		if path.startswith("/api/v2/method/"):
			doctype, separator, method = path[len("/api/v2/method/") :].rpartition("/")
			return V2_RPC, {"method": method, **({"doctype": doctype} if separator else {})}
		raise LookupError(path)


def _resolve(dotted: str):
	"""`frappe.get_attr`: the core modules of this package, and named stand-ins for the rest."""
	if dotted == "run_doc_method":
		return RUN_DOC_METHOD
	if dotted == "upload_file":
		return UPLOAD
	module, name = dotted.rsplit(".", 1)
	if module.startswith("platform_core."):
		return getattr(importlib.import_module(module), name)
	return _named(module, name)


def _doctype_module(doctype: str):
	package = "insights.insights" if doctype.startswith("Insights ") else "frappe.core"
	scrubbed = doctype.lower().replace(" ", "_")
	return SimpleNamespace(__name__=f"{package}.doctype.{scrubbed}.{scrubbed}")


class Site:
	"""One isolated "cc-p434" trial site: members, branch rights, roles and Insights records."""

	def __init__(self) -> None:
		self.members = {NORTH: "North", SOUTH: "South"}
		self.roles = {NORTH: ["Insights User"], SOUTH: ["Insights User"], OUTSIDER: ["Insights User"]}
		self.role_desk_access = {"Insights User": 1, "Insights Admin": 1}
		self.charts: dict[str, dict] = {}
		# Saved Insights records, by document type and name.
		self.records: dict[tuple[str, str], dict] = {}


class Harness:
	def __init__(self) -> None:
		self.site = Site()
		# The core allowlist names no Insights method and imports the whole API, so it is left out.
		self.hook_values = {**_hook_values(), "website_user_allowed_methods": []}
		self.frappe = self._frappe()
		self.insights_version = "3.52.2"
		self.ran: list[tuple[str, str]] = []

	def _frappe(self) -> types.ModuleType:
		site, declared = self.site, self.hook_values

		def throw(message, exc=None, *args, **kwargs):
			raise (exc or frappe.ValidationError)(message)

		frappe = types.ModuleType("frappe")
		frappe.__path__ = []
		frappe.ValidationError = type("ValidationError", (ValueError,), {})
		frappe.PermissionError = type("PermissionError", (PermissionError,), {"http_status_code": 403})
		frappe.DoesNotExistError = type("DoesNotExistError", (LookupError,), {})
		frappe.throw = throw
		frappe.session = SimpleNamespace(user="Guest")
		frappe.local = SimpleNamespace(request=None)
		frappe.flags = {}
		frappe.form_dict = {}
		frappe.get_roles = lambda user=None: ["Guest", *site.roles.get(user or frappe.session.user, [])]
		frappe._ = lambda text, *args, **kwargs: text
		frappe.__dict__.update({"get_hooks": lambda name: list(declared.get(name) or [])})
		frappe.get_attr = _resolve
		frappe.override_whitelisted_method = lambda method: method
		frappe.get_installed_apps = lambda: ["frappe", "platform_core", "insights"]
		frappe.whitelisted = set()
		frappe.guest_methods = set()
		frappe.allowed_http_methods_for_whitelisted_func = {}

		def expose(allow_guest=False, xss_safe=False, methods=None, rate_limit=None):
			allowed = ("GET", "POST", "PUT", "DELETE", "QUERY") if not methods else (
				(methods,) if isinstance(methods, str) else tuple(methods)
			)
			if "GET" in allowed and "QUERY" not in allowed:
				allowed = (*allowed, "QUERY")

			def decorate(fn):
				frappe.whitelisted.add(fn)
				frappe.allowed_http_methods_for_whitelisted_func[fn] = allowed
				if allow_guest:
					frappe.guest_methods.add(fn)
				return fn

			return decorate

		frappe.__dict__["whitelist"] = expose
		def exists(doctype, name=None):
			return (doctype, name) in site.records if doctype != "Role" else name in site.role_desk_access

		def set_value(doctype, name, values, update_modified=True):
			site.records[(doctype, name)].update(values)

		def get_all(doctype, fields=None, pluck=None, **kwargs):
			return [name for (kind, name) in site.records if kind == doctype]

		frappe.db = SimpleNamespace(exists=exists, set_value=set_value)
		frappe.get_all = get_all

		def get_doc(doctype, name):
			if doctype != "Role":
				return SimpleNamespace(doctype=doctype, name=name, get=site.records[(doctype, name)].get)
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
			"frappe.api": stub("frappe.api", API_URL_MAP=Routes(), v1=SimpleNamespace(handle_rpc_call=V1_RPC),
				v2=SimpleNamespace(handle_rpc_call=V2_RPC, logout=None, get_meta=None)),
			"frappe.core": stub("c"), "frappe.core.doctype": stub("d"), "frappe.core.doctype.server_script": stub("s"),
			"frappe.core.doctype.server_script.server_script_utils": stub("u", get_server_script_map=dict),
			"frappe.handler": stub("h", get_attr=_resolve, logout=None),
			"frappe.modules": stub("m"), "frappe.modules.utils": stub("mu", load_doctype_module=_doctype_module),
			"frappe.permissions": stub("p", is_system_user=lambda: False),
			"werkzeug": stub("w"), "werkzeug.exceptions": stub("we", HTTPException=LookupError),
			"platform_core.site_guard": stub("sg", verify_current_request=lambda **kwargs: None),
			"platform_core.identity.api": identity,
			"insights": stub("insights", __version__=self.insights_version),
		}

	# The Frappe call sites.
	def request(self, user: str, path: str, form: dict, method: str = "POST", raw_form: bool = False) -> None:
		"""One HTTP request after sign-in: every `auth_hooks` entry of this task, in order."""
		self.frappe.session.user = user
		self.frappe.local.request = SimpleNamespace(path=path, method=method, environ={"PATH_INFO": path})
		self.frappe.form_dict = dict(form) if raw_form else {
			key: json.dumps(field) if isinstance(field, (dict, list)) else field for key, field in form.items()
		}
		for entry in self.frappe.get_hooks("auth_hooks"):
			if entry.startswith("platform_core.access.insights_access."):
				self.frappe.get_attr(entry)()

	def save(self, doctype: str, doc: dict, user: str = "Administrator") -> None:
		"""A record save: the `validate` entries of `doc_events` for the document type."""
		self.frappe.session.user = user
		record = SimpleNamespace(doctype=doctype, get=doc.get)
		entries = (self.hook_values["doc_events"].get(doctype) or {}).get("validate") or []
		for entry in [entries] if isinstance(entries, str) else entries:
			self.frappe.get_attr(entry)(record, "validate")
		if doctype == "Insights Chart v3":
			self.site.charts[doc["name"]] = doc

	def run(self, doctype: str, method: str, user: str, fields: dict, *args, **kwargs):
		"""A run method on the class Frappe builds from `extend_doctype_class` over the Insights class."""
		self.frappe.session.user = user
		upstream = type("Upstream", (), {
			"get": lambda doc, key, default=None: doc.__dict__.get(key, default),
			"check_permission": lambda doc, permtype="read": None,
			method: lambda doc, *a, **kw: self.ran.append((doctype, method)),
		})
		entries = self.hook_values["extend_doctype_class"].get(doctype) or []
		document = type("Extended", (*(self.frappe.get_attr(entry) for entry in entries), upstream), {})()
		document.__dict__.update(fields, doctype=doctype)
		return getattr(document, method)(*args, **kwargs)

	def run_doc_method(self, doctype: str, method: str, user: str, fields: dict,
		http_method: str = "POST", args: dict | None = None):
		"""`frappe.handler.run_doc_method` (`frappe/handler.py:341-355`) over the extended class."""
		self.frappe.session.user = user
		upstream = type("Upstream", (), {
			"get": lambda doc, key, default=None: doc.__dict__.get(key, default),
			"check_permission": lambda doc, permtype="read": None,
			method: lambda doc: self.ran.append((doctype, method)),
		})
		entries = self.hook_values["extend_doctype_class"].get(doctype) or []
		document = type("Extended", (*(self.frappe.get_attr(entry) for entry in entries), upstream), {})()
		document.__dict__.update(fields, doctype=doctype)
		method_obj = getattr(document, method)
		fn = getattr(method_obj, "__func__", method_obj)
		if fn not in self.frappe.whitelisted or (user == "Guest" and fn not in self.frappe.guest_methods):
			self.frappe.throw("not whitelisted", self.frappe.PermissionError)
		if http_method not in self.frappe.allowed_http_methods_for_whitelisted_func.get(fn, ()):
			self.frappe.throw("http method not allowed", self.frappe.PermissionError)
		fnargs = list(inspect.signature(method_obj).parameters)
		if not fnargs:
			return method_obj()
		if "args" in fnargs or not isinstance(args, dict):
			return method_obj(args)
		return method_obj(**args)

	def method_allowed(self, user: str, target, form: dict) -> bool:
		self.frappe.session.user = user
		path = "/api/v2/method/run_doc_method" if target is V2_RUN_DOC_METHOD else "/api/method/x"
		self.frappe.local.request = SimpleNamespace(path=path, method="POST", environ={"PATH_INFO": path})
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

	def refused(self, exc=None):
		return self.assertRaises(exc or self.harness.frappe.PermissionError)

	def test_a_no_content_shows_one_users_rows_to_another(self) -> None:
		# The owner tries to share their rows: the chart would run with the owner's rights.
		for change in ({"run_as_owner": 1}, {"visibility": "Public", "run_as_owner": 1}, {"visibility": "Public"}):
			with self.subTest(change=change), self.refused():
				self.harness.save("Insights Chart v3", {"name": "orders-by-branch", "owner": NORTH, **change})
		with self.refused():
			self.harness.save("Insights Dashboard v3", {"name": "sales", "visibility": "Public"})
		# An alert runs as its author and mails the rows to any address.
		with self.refused():
			self.harness.save("Insights Alert", {"name": "daily", "recipients": "eda@cc-p434-other.example.test"})

	def test_a_only_the_site_database_without_a_connection_is_a_source(self) -> None:
		for source in (
			{"name": "other-db", "is_site_db": 0},
			{"name": "other-db", "is_site_db": 1},
			{"name": "Site DB", "is_site_db": 0},
			{"name": "Site DB", "is_site_db": 1, "host": "db.other-tenant.example.test"},
			{"name": "Site DB", "is_site_db": 1, "connection_string": "mysql://x@db.example.test/other"},
			{"name": "Site DB", "is_site_db": 1, "api_base_url": "https://api.example.test"},
		):
			with self.subTest(source=source), self.refused():
				self.harness.save("Insights Data Source v3", source)
		self.harness.save("Insights Data Source v3", {"name": "Site DB", "is_site_db": 1, "host": "", "port": 0})

	def test_b_member_reaches_insights_with_the_panel_session(self) -> None:
		form = {"data_source": "Site DB", "table_name": "tabSales Order"}
		# The member reaches the Insights list with the panel session, as a Website User.
		self.assertTrue(self.harness.method_allowed(NORTH, GET_COLUMNS, form))
		self.assertTrue(self.harness.method_allowed(SOUTH, GET_LIST, {"doctype": "Insights Chart v3"}))
		# A generic method on a core type, and any user without a membership, stay closed.
		self.assertFalse(self.harness.method_allowed(NORTH, GET_LIST, {"doctype": "User"}))
		self.assertFalse(self.harness.method_allowed(OUTSIDER, GET_COLUMNS, form))
		# The Insights roles lose Desk access, so idpass may give them to Website Users.
		self.adapter.apply_settings("insights")
		self.assertEqual(self.harness.site.role_desk_access, {"Insights User": 0, "Insights Admin": 0})

	def test_b_every_document_type_of_a_record_call_is_an_insights_type(self) -> None:
		chart, query = "Insights Chart v3", "Insights Query v3"
		allowed = [
			(GET_LIST, {"doctype": chart}),
			(RUN_DOC_METHOD, {"docs": {"doctype": query, "name": "q1"}, "method": "execute"}),
			(RUN_DOC_METHOD, {"dt": query, "dn": "q1", "method": "execute"}),
			(V2_RUN_DOC_METHOD, {"document": {"doctype": query, "name": "q1"}, "method": "execute"}),
			(SAVE, {"doc": {"doctype": chart, "name": "c1"}}),
			(DELETE, {"doctype": chart, "name": "c1"}),
		]
		# Each call names a core type in a field the method reads, or beside an Insights type.
		forged = [
			(GET_LIST, {"doctype": "User", "dt": chart}),
			(GET_LIST, {"doctype": chart, "parent": "User"}),
			(GET_LIST, {"dt": chart}),
			(RUN_DOC_METHOD, {"docs": {"doctype": "User", "name": "x"}, "dt": query, "method": "save"}),
			(RUN_DOC_METHOD, {"docs": " {not json", "dt": query, "method": "save"}),
			(V2_RUN_DOC_METHOD, {"document": {"doctype": "User", "name": "x"}, "doctype": query}),
			(SAVE, {"doc": {"doctype": "User", "name": "x"}, "doctype": chart}),
			(SAVE, {"doc": {"doctype": chart, "parenttype": "User"}}),
			(DELETE, {"doctype": "User", "name": "x", "doc": {"doctype": chart}}),
			(DELETE, {"doctype": "Insights Query", "name": "legacy-v2"}),
		]
		form = lambda fields: {k: json.dumps(v) if isinstance(v, dict) else v for k, v in fields.items()}  # noqa: E731
		for target, fields in allowed:
			with self.subTest(target=target.__qualname__, fields=fields):
				self.assertTrue(self.harness.method_allowed(NORTH, target, form(fields)))
		for target, fields in forged:
			with self.subTest(target=target.__qualname__, fields=fields):
				self.assertFalse(self.harness.method_allowed(NORTH, target, form(fields)))

	def test_c_written_sql_is_refused(self) -> None:
		refused = self.adapter.SqlRefusedError
		attempts = [
			("/api/method/run_doc_method", {"docs": NATIVE, "method": "execute"}),
			("/api/method/insights.api.workbooks.import_workbook", {"workbook": {"queries": [NATIVE]}}),
			("/api/method/frappe.client.save", {"doc": {"doctype": "Insights Query v3", "operations": [
				{"type": "mutate", "expression": {"expression": "q.sql('select 1')"}}]}}),
			("/api/resource/Insights Query v3/q1", {"operations": [{"type": "code", "code": "frappe.db.sql('x')"}]}),
		]
		for path, form in attempts:
			for user in (NORTH, "Administrator"):
				with self.subTest(path=path, user=user), self.assertRaises(refused):
					self.harness.request(user, path, form)
		with self.assertRaises(refused):
			self.harness.save("Insights Query v3", NATIVE)
		# A builder query without SQL runs and saves.
		builder = {"doctype": "Insights Query v3", "operations": [
			{"type": "source", "table": {"table_name": "tabSales Order"}},
			{"type": "mutate", "expression": {"expression": "t1.amount * 2"}}]}
		self.harness.request(NORTH, "/api/method/run_doc_method", {"docs": builder, "method": "execute"})
		self.harness.save("Insights Query v3", builder)

	def test_c_sql_behind_leading_space_or_in_unparsed_json_is_refused(self) -> None:
		refused = self.adapter.SqlRefusedError
		spaced = " \n" + json.dumps(NATIVE)
		attempts = [
			("/api/method/run_doc_method", {"docs": spaced, "method": "execute"}),
			("/api/method/frappe.client.save", {"doc": spaced}),
			("/api/resource/Insights Query v3/q1", {"operations": " " + json.dumps(NATIVE["operations"])}),
			("/api/resource/Insights Query v3/q1", {"operations": "[{'type': 'sql'}]"}),
			("/api/resource/Insights Chart v3/c1", {"config": "{not json"}),
			("/api/method/frappe.client.save", {"doc": "{'doctype': 'Insights Query v3'}"}),
		]
		for path, form in attempts:
			with self.subTest(path=path, form=form), self.assertRaises(refused):
				self.harness.request(NORTH, path, form)
		for doctype, doc in (
			("Insights Query v3", {"operations": " " + json.dumps(NATIVE["operations"])}),
			("Insights Query v3", {"operations": "select 1"}),
			("Insights Chart v3", {"name": "c1", "config": "\t{bad"}),
		):
			with self.subTest(doctype=doctype, doc=doc), self.assertRaises(refused):
				self.harness.save(doctype, doc)

	def test_c_expression_calls_only_allowed_functions_and_columns(self) -> None:
		refused = self.adapter.SqlRefusedError
		for expression in (
			"t1.get_backend().raw_sql('select margin from `tabSales Order`')",
			"amount.op().to_expr()",
			"get_backend(t1)",
			"t1.op",
			"raw_sql",
			"ibis.read_csv('/etc/passwd')",
			"__import__('os')",
			"[x for x in t1]",
			"sum(amount",
		):
			query = {"operations": [{"type": "mutate", "expression": {"expression": expression}}]}
			with self.subTest(expression=expression), self.assertRaises(refused):
				self.harness.save("Insights Query v3", query)
		for expression in (
			"sum(amount) * 2",
			"if_else(t1.amount > 10, 'big', 'small')",
			"amount.round(2)",
			"ibis.coalesce(t1['amount'], 0)",
			"count_if(branch == 'North')",
		):
			query = {"operations": [{"type": "mutate", "expression": {"expression": expression}}]}
			with self.subTest(expression=expression):
				self.harness.save("Insights Query v3", query)

	def test_c_v2_method_paths_are_scanned(self) -> None:
		refused = self.adapter.SqlRefusedError
		for path, form in (
			("/api/v2/method/run_doc_method", {"document": NATIVE, "method": "execute"}),
			("/api/v2/method/Insights Query v3/execute", {"operations": NATIVE["operations"]}),
			("/api/v2/method/insights.api.workbooks.import_workbook", {"workbook": {"queries": [NATIVE]}}),
		):
			with self.subTest(path=path), self.assertRaises(refused):
				self.harness.request(NORTH, path, form)
		document = {"doctype": "Insights Query v3", "name": "q1"}
		self.assertTrue(self.harness.method_allowed(NORTH, V2_RUN_DOC_METHOD, {"document": json.dumps(document)}))

	def test_a_unsaved_documents_in_a_request_obey_the_save_rules(self) -> None:
		chart, source = "Insights Chart v3", "Insights Data Source v3"
		self.harness.site.records[(source, "Site DB")] = {"name": "Site DB", "is_site_db": 1}
		outside = {"type": "source", "table": {"type": "table", "data_source": "warehouse", "table_name": "x"}}
		attempts = [
			("/api/method/run_doc_method", {"docs": {"doctype": chart, "name": "new-1", "run_as_owner": 1},
				"method": "get_data"}),
			("/api/v2/method/run_doc_method", {"document": {"doctype": chart, "visibility": "Public"}}),
			("/api/method/frappe.client.save", {"doc": {"doctype": "Insights Dashboard v3", "visibility": "Public"}}),
			("/api/method/frappe.client.insert", {"doc": {"doctype": source, "name": "x", "host": "db.example.test"}}),
			("/api/resource/Insights Alert", {"recipients": "eda@cc-p434-other.example.test"}),
			("/api/resource/Insights Chart v3/c1", {"run_as_owner": 1}),
			("/api/resource/Insights Data Source v3/Site DB", {"host": "db.other-tenant.example.test"}),
			("/api/method/insights.api.workbooks.import_workbook", {"workbook": {"charts": [{"run_as_owner": 1}]}}),
			("/api/method/run_doc_method", {"docs": {"doctype": "Insights Query v3", "operations": [outside]}}),
		]
		for path, form in attempts:
			with self.subTest(path=path, form=form), self.refused():
				self.harness.request(NORTH, path, form)
		self.harness.request(NORTH, "/api/resource/Insights Data Source v3/Site DB", {"title": "Site"}, "PUT")
		self.harness.request(NORTH, "/api/method/run_doc_method",
			{"docs": {"doctype": chart, "name": "new-1", "visibility": "Everyone"}, "method": "get_data"})

	def test_b_a_member_who_left_reaches_no_insights_entry(self) -> None:
		self.harness.site.members.pop(SOUTH)
		entries = [
			("/insights", {}),
			("/insights/workbooks/wb-1", {}),
			("/_insights", {}),
			("/api/resource/Insights Chart v3", {}),
			("/api/v2/document/Insights Chart v3/orders-by-branch", {}),
			("/api/method/insights.api.view.get_chart_data", {"chart": "orders-by-branch"}),
		]
		for user in (SOUTH, "Guest"):
			for path, form in entries:
				with self.subTest(user=user, path=path), self.refused():
					self.harness.request(user, path, form, "GET")
		for path, form in entries:
			self.harness.request(NORTH, path, form, "GET")
		# An unrelated page starting with "insights" is not an Insights page.
		self.harness.request("Guest", "/insights-note", {}, "GET")
		self.assertFalse(self.harness.method_allowed(SOUTH, GET_COLUMNS, {"data_source": "Site DB"}))
		with self.refused():
			self.harness.save("Insights Chart v3", {"name": "c2", "visibility": "Everyone"}, SOUTH)
		# The record hooks of Frappe close every Insights record to them, and to a guest.
		access_hooks = self.access_hooks()
		chart = SimpleNamespace(doctype="Insights Chart v3", get={}.get)
		for user in (SOUTH, "Guest"):
			self.assertFalse(access_hooks.has_permission(chart, "read", user))
			self.assertEqual(access_hooks.query_conditions(user, "Insights Chart v3"), "never")
		self.assertTrue(access_hooks.has_permission(chart, "read", NORTH))
		self.assertIsNone(access_hooks.query_conditions(NORTH, "Insights Chart v3"))

	def test_b_read_calls_on_insights_records_pass(self) -> None:
		records = self.harness.site.records
		records[("Insights Data Source v3", "Site DB")] = {"name": "Site DB", "is_site_db": 1}
		records[("Insights Chart v3", "orders-by-branch")] = {"name": "orders-by-branch", "visibility": "Everyone"}
		reads = [
			("/api/method/frappe.client.get", {"doctype": "Insights Data Source v3", "name": "Site DB"}),
			("/api/method/frappe.client.get", {"doctype": "Insights Chart v3", "name": "orders-by-branch"}),
			("/api/method/insights.api.get_doc", {"doctype": "Insights Data Source v3", "name": "Site DB"}),
			("/api/method/frappe.client.get_list", {"doctype": "Insights Data Source v3"}),
			("/api/method/frappe.client.get_list", {"doctype": "Insights Alert"}),
			("/api/method/frappe.client.get_value", {"doctype": "Insights Data Source v3", "fieldname": "status"}),
			("/api/method/frappe.client.get_count", {"doctype": "Insights Alert"}),
			("/api/resource/Insights Data Source v3/Site DB", {}),
		]
		for path, form in reads:
			with self.subTest(path=path, form=form):
				self.harness.request(NORTH, path, form, "GET")
		self.assertTrue(self.harness.method_allowed(NORTH, GET, {"doctype": "Insights Data Source v3", "name": "Site DB"}))
		self.assertTrue(self.harness.method_allowed(NORTH, GET_VALUE, {"doctype": "Insights Chart v3"}))
		self.assertTrue(self.harness.method_allowed(NORTH, GET_COUNT, {"doctype": "Insights Query v3"}))
		self.assertFalse(self.harness.method_allowed(NORTH, GET, {"doctype": "User", "name": NORTH}))
		self.assertFalse(self.harness.method_allowed(NORTH, GET, {"doctype": "Insights Chart v3", "parent": "User"}))

	def test_a_connection_test_with_untyped_data_source_dict_is_refused(self) -> None:
		payloads = (
			{"database_type": "PostgreSQL", "host": "db.other-tenant.example.test", "port": 5432},
			{"name": "Site DB", "is_site_db": 1, "database_type": "SQLite", "database_name": "other"},
			{"name": "Site DB", "is_site_db": 1},
		)
		endpoints = (
			"/api/method/insights.api.data_sources.test_connection",
			"/api/v2/method/insights.api.data_sources.test_connection",
			"/api/method/insights.api.data_sources.create_data_source",
		)
		for path in endpoints:
			for source in payloads:
				for raw_form in (True, False):
					with self.subTest(path=path, source=source, raw_form=raw_form), self.refused():
						self.harness.request(NORTH, path, {"data_source": source}, "POST", raw_form=raw_form)

	def test_c_saved_invalid_records_can_be_deleted_or_fixed_by_a_member(self) -> None:
		builder_op = {"type": "source", "table": {"type": "table", "data_source": "Site DB", "table_name": "tabSales Order"}}
		records = self.harness.site.records
		records[("Insights Query v3", "old-sql")] = dict(NATIVE, name="old-sql")
		records[("Insights Query v3", "clean-q")] = {"name": "clean-q", "operations": json.dumps([builder_op])}
		records[("Insights Chart v3", "old-chart")] = {"name": "old-chart", "query": "old-sql", "run_as_owner": 1}
		records[("Insights Dashboard v3", "old-board")] = {"name": "old-board", "visibility": "Public"}
		records[("Insights Alert", "old-alert")] = {"name": "old-alert", "disabled": 0}
		records[("Insights Data Source v3", "warehouse")] = {"name": "warehouse", "host": "db.example.test"}
		# Membership is still checked on delete and write.
		for user in (OUTSIDER, "Guest"):
			with self.subTest(user=user), self.refused():
				self.harness.request(user, "/api/resource/Insights Query v3/old-sql", {}, "DELETE")
			with self.subTest(user=user), self.refused():
				self.harness.request(user, "/api/method/frappe.client.delete", {"doctype": "Insights Alert", "name": "old-alert"})
		# DELETE on a document method URL, or a spoofed `cmd=frappe.client.delete`, is not a deletion.
		with self.refused():
			self.harness.request(NORTH, "/api/v2/document/Insights Query v3/old-sql/method/execute", {}, "DELETE")
		with self.refused():
			self.harness.request(NORTH, "/api/v2/document/Insights Query v3/old-sql/method/execute",
				{"cmd": "frappe.client.delete", "doctype": "Insights Query v3"})
		# Partial writes that leave invalid fields or references on the merged document are refused.
		for path, form, method in (
			("/api/resource/Insights Query v3/old-sql", {"title": "Renamed"}, "PUT"),
			("/api/method/frappe.client.save", {"doc": {"doctype": "Insights Query v3", "name": "old-sql", "title": "Renamed"}}, "POST"),
			("/api/method/frappe.client.set_value", {"doctype": "Insights Query v3", "name": "old-sql", "fieldname": "title", "value": "Renamed"}, "POST"),
			("/api/resource/Insights Chart v3/old-chart", {"run_as_owner": 0}, "PUT"),
			("/api/method/frappe.client.set_value", {"doctype": "Insights Chart v3", "name": "old-chart", "fieldname": "run_as_owner", "value": 1}, "POST"),
		):
			with self.subTest(path=path, form=form), self.refused():
				self.harness.request(NORTH, path, form, method)
		# Writes whose merged document passes the rules fix the saved record.
		fixed_query = {"is_native_query": 0, "operations": [builder_op]}
		self.harness.request(NORTH, "/api/resource/Insights Query v3/old-sql", fixed_query, "PUT")
		self.harness.request(NORTH, "/api/method/frappe.client.save",
			{"doc": {"doctype": "Insights Query v3", "name": "old-sql", **fixed_query}}, "POST")
		self.harness.request(NORTH, "/api/method/frappe.client.save",
			{"doc": {"doctype": "Insights Chart v3", "name": "old-chart", "run_as_owner": 0, "query": "clean-q"}}, "POST")
		self.harness.request(NORTH, "/api/v2/document/Insights Dashboard v3/old-board", {"visibility": "Private"}, "PATCH")
		# Deletions of old SQL queries, alerts and external sources pass for an active member.
		for path, form, method in (
			("/api/resource/Insights Query v3/old-sql", {}, "DELETE"),
			("/api/v2/document/Insights Alert/old-alert", {}, "DELETE"),
			("/api/resource/Insights Data Source v3/warehouse", {}, "DELETE"),
			("/api/method/frappe.client.delete", {"doctype": "Insights Query v3", "name": "old-sql"}, "POST"),
			("/api/method/frappe.client.delete", {"doctype": "Insights Alert", "name": "old-alert"}, "POST"),
			("/api/method/frappe.client.delete", {"doctype": "Insights Data Source v3", "name": "warehouse"}, "POST"),
		):
			with self.subTest(path=path, form=form, method=method):
				self.harness.request(NORTH, path, form, method)

	def test_c_saved_sql_is_checked_again_when_it_runs(self) -> None:
		builder_ops = json.dumps([{"type": "source", "table": {"type": "table", "data_source": "Site DB", "table_name": "tabSales Order"}}])
		records = self.harness.site.records
		records[("Insights Query v3", "old-sql")] = dict(NATIVE, name="old-sql")
		records[("Insights Query v3", "clean-q")] = {"name": "clean-q", "is_native_query": 0, "operations": builder_ops}
		records[("Insights Query v3", "on-old")] = {"name": "on-old", "operations": json.dumps([
			{"type": "source", "table": {"type": "query", "query_name": "old-sql"}}])}
		records[("Insights Chart v3", "old-chart")] = {"name": "old-chart", "query": "old-sql", "run_as_owner": 1}
		records[("Insights Dashboard v3", "old-board")] = {"name": "old-board", "visibility": "Public"}
		records[("Insights Alert", "old-alert")] = {"name": "old-alert", "disabled": 0}
		records[("Insights Data Source v3", "warehouse")] = {"name": "warehouse", "host": "db.example.test"}
		for path, form in (
			("/api/method/run_doc_method", {"dt": "Insights Query v3", "dn": "old-sql", "method": "execute"}),
			("/api/v2/document/Insights Query v3/old-sql/method/execute", {}),
			("/api/method/run_doc_method", {"docs": {"doctype": "Insights Query v3", "name": "on-old"}}),
			("/api/method/insights.api.view.get_chart_data", {"chart": "old-chart"}),
			("/api/method/insights.api.view.get_chart_data", {"chart": "old-chart", "cmd": "frappe.ping"}),
		):
			with self.subTest(path=path, form=form), self.refused():
				self.harness.request(NORTH, path, form)
		# After every migration the old content is closed: SQL query, owner rights, public board, alert and source.
		self.adapter.apply_settings()
		self.assertEqual((
			records[("Insights Query v3", "old-sql")]["is_native_query"],
			records[("Insights Query v3", "old-sql")]["operations"],
			records[("Insights Query v3", "clean-q")]["operations"],
			records[("Insights Chart v3", "old-chart")]["run_as_owner"],
			records[("Insights Dashboard v3", "old-board")]["visibility"],
			records[("Insights Alert", "old-alert")]["disabled"],
			records[("Insights Data Source v3", "warehouse")]["status"]),
			(0, "[]", builder_ops, 0, "Private", 1, "Inactive"))

	def test_c_only_listed_operation_types_run_on_the_pinned_version(self) -> None:
		for kind in ("sql", "sql_column", "code", "python", "raw", "Source", None):
			query = {"operations": [{"type": kind, "table": {"type": "table", "table_name": "tabSales Order"}}]}
			with self.subTest(kind=kind), self.assertRaises(self.adapter.SqlRefusedError):
				self.harness.save("Insights Query v3", query)
		for kind in ("source", "filter", "summarize", "order_by", "limit", "pivot_wider"):
			self.harness.save("Insights Query v3", {"operations": [{"type": kind}]})
		# Another Insights version is closed: its operations, page and paths are not reviewed.
		sys.modules["insights"].__version__ = "3.53.0"
		for path, form in (("/insights", {}), ("/api/method/insights.api.view.get_chart_data", {"chart": "x"})):
			with self.subTest(path=path), self.refused():
				self.harness.request(NORTH, path, form, "GET")
		self.assertFalse(self.harness.method_allowed(NORTH, GET_COLUMNS, {"data_source": "Site DB"}))

	def test_c_every_unrecognized_request_shape_that_reaches_insights_is_refused(self) -> None:
		# One table over the path, `cmd`, `doc`, `docs` and `dt`: no shape the guard cannot read passes.
		clean = {"doctype": "Insights Query v3", "name": "q1"}
		run = {"method": "execute"}
		shapes = [
			("path", "/api/method/run_doc_method", {"docs": [NATIVE], **run}),
			("path", "/api/v1/method/run_doc_method", {"docs": [clean], **run}),
			("cmd", "/", {"cmd": "run_doc_method", "docs": [NATIVE], **run}),
			("doc", "/api/method/frappe.client.save", {"doc": [clean]}),
			("doc", "/api/method/frappe.client.insert", {"doc": {"doctype": ["Insights Query v3"], "name": "q1"}}),
			("docs", "/api/method/run_doc_method", {"docs": {"doctype": {"name": "Insights Query v3"}}, **run}),
			("docs", "/api/method/frappe.client.insert_many", {"docs": [clean]}),
			("dt", "/api/method/run_doc_method", {"dt": ["Insights Query v3"], "dn": "q1", **run}),
			("dt", "/", {"cmd": "run_doc_method", "dt": {"Insights Query v3": 1}, "dn": "q1", **run}),
		]
		for field, path, form in shapes:
			with self.subTest(field=field, path=path, form=form), self.refused():
				self.harness.request(NORTH, path, form, raw_form=field == "dt")
		# The same shapes on other document types are not Insights requests and pass.
		self.harness.request(NORTH, "/api/method/frappe.client.insert_many", {"docs": [{"doctype": "ToDo"}]})
		self.harness.request(NORTH, "/api/method/run_doc_method", {"docs": {"doctype": "ToDo", "name": "t1"}, **run})

	def test_c_a_method_on_a_saved_record_is_checked_against_the_saved_record(self) -> None:
		# Frappe 16 `api/v1.py:153` sends a POST on a named record to `execute_doc_method` (`:114-131`),
		# which runs the method on the saved record and ignores the request's fields.
		builder_op = {"type": "source", "table": {"type": "table", "data_source": "Site DB", "table_name": "tabSales Order"}}
		self.harness.site.records[("Insights Query v3", "old-sql")] = dict(NATIVE, name="old-sql")
		cover = {"is_native_query": 0, "operations": [builder_op]}
		for path, form, method in (
			("/api/resource/Insights Query v3/old-sql", {"run_method": "execute", **cover}, "POST"),
			("/api/v1/resource/Insights Query v3/old-sql", {"run_method": "execute", **cover}, "POST"),
			("/api/resource/Insights Query v3/old-sql", cover, "POST"),
			("/api/resource/Insights Query v3/old-sql", {"run_method": "execute", **cover}, "PUT"),
			("/api/resource/Insights Query v3/old-sql", {"run_method": "execute", **cover}, "GET"),
		):
			with self.subTest(path=path, method=method, form=form), self.refused():
				self.harness.request(NORTH, path, form, method)
		# A plain update still fixes the saved record.
		self.harness.request(NORTH, "/api/resource/Insights Query v3/old-sql", cover, "PUT")

	def test_c_an_insights_run_checks_the_document_and_its_saved_copy_where_it_runs(self) -> None:
		# The run methods of Insights v3.52.2: every query build (`insights_query_v3.py:228-243`), the
		# query of a chart (`insights_chart_v3.py:528`), a connection (`insights_data_source_v3.py:293`)
		# and an alert (`insights_alert.py:221,392,404,501`). No request shape reaches them unchecked.
		records = self.harness.site.records
		records[(QUERY, "old-sql")] = dict(NATIVE, name="old-sql")
		records[(CHART, "owner-chart")] = {"name": "owner-chart", "run_as_owner": 1}
		cover = {"is_native_query": 0, "operations": BUILDER}
		for doctype, method, user, fields in (
			(QUERY, "get_builder", NORTH, {**cover, "name": "old-sql"}),
			(QUERY, "get_builder", NORTH, {**NATIVE, "name": "new-1"}),
			(QUERY, "get_builder", OUTSIDER, {**cover, "name": "new-1"}),
			(CHART, "get_query", NORTH, {"name": "owner-chart", "run_as_owner": 0}),
			(CHART, "get_query", NORTH, {"name": "c-new", "visibility": "Public"}),
			(SOURCE, "_get_ibis_backend", NORTH, {"name": "warehouse", "host": "db.example.test"}),
			(SOURCE, "_get_ibis_backend", NORTH, {"name": "Site DB", "is_site_db": 1, "database_name": "other"}),
			*((ALERT, method, "Administrator", {"name": "daily"})
				for method in ("send_alert", "test_alert", "run_query", "run_message_queries")),
		):
			with self.subTest(doctype=doctype, method=method, user=user, fields=fields), self.refused():
				self.harness.run(doctype, method, user, fields)
		self.assertEqual(self.harness.ran, [])
		self.harness.run(QUERY, "get_builder", NORTH, {**cover, "name": "clean"})
		self.harness.run(CHART, "get_query", SOUTH, {"name": "c1", "visibility": "Everyone"})
		self.harness.run(SOURCE, "_get_ibis_backend", NORTH, {"name": "Site DB", "is_site_db": 1})
		self.assertEqual(self.harness.ran, [(QUERY, "get_builder"), (CHART, "get_query"), (SOURCE, "_get_ibis_backend")])

	def test_c_a_saved_sql_query_is_refused_in_every_request_shape(self) -> None:
		# Frappe 16 runs `cmd` before any `/api/` path (`frappe/app.py:122-133`).
		self.harness.site.records[(QUERY, "old-sql")] = dict(NATIVE, name="old-sql")
		self.harness.site.records[(QUERY, "7")] = dict(NATIVE, name="7")
		cover, run = {"is_native_query": 0, "operations": BUILDER}, {"method": "execute"}
		on_record = {"cmd": "run_doc_method", "dt": QUERY, "dn": "old-sql", **run, **cover}
		upload = {"method": "insights.api.workbooks.import_workbook", "workbook": {"queries": [{"name": "q9", "is_native_query": 1}]}}
		for shape, path, form, method in (
			("cmd on a record write", "/api/resource/Insights Query v3/old-sql", on_record, "PUT"),
			("cmd on a v2 record write", "/api/v2/document/Insights Query v3/old-sql", on_record, "PATCH"),
			("cmd on a new record", "/api/resource/Insights Query v3", on_record, "POST"),
			("cmd on the root", "/", on_record, "POST"),
			("dt and dn", "/api/method/run_doc_method", {"dt": QUERY, "dn": "old-sql", **run}, "POST"),
			("number dn", "/api/method/run_doc_method", {"dt": QUERY, "dn": 7, **run}, "POST"),
			("number name", "/api/method/frappe.client.get", {"doctype": QUERY, "name": 7}, "GET"),
			("docs", "/api/method/run_doc_method", {"docs": {"doctype": QUERY, "name": "old-sql"}, **run}, "POST"),
			("v2 document", "/api/v2/method/run_doc_method", {"document": {"doctype": QUERY, "name": "old-sql"}, **run}, "POST"),
			("v2 record method", "/api/v2/document/Insights Query v3/old-sql/method/execute", {}, "POST"),
			("run_method", "/api/resource/Insights Query v3/old-sql", {"run_method": "execute", **cover}, "POST"),
			("upload_file", "/api/method/upload_file", upload, "POST"),
			("v2 upload_file", "/api/v2/method/upload_file", upload, "POST"),
		):
			with self.subTest(shape=shape), self.refused():
				self.harness.request(NORTH, path, form, method)
		# Where it runs, the saved query is refused whatever the request carried.
		with self.refused():
			self.harness.run(QUERY, "get_builder", NORTH, {**cover, "name": "old-sql"})

	def test_c_written_python_is_refused_before_insights_runs_it(self) -> None:
		# Insights v3.52.2 runs written Python in a table's validate (`insights_table_v3.py:65-72`), its import
		# (`data_warehouse.py:935-941`), an import job (`insights_table_import_job.py:183-209`) and a team's
		# validate (`insights_team.py:62-74`). The check runs before the Insights method, in every user's call.
		records = self.harness.site.records
		records[(TABLE, "t-old")] = {"name": "t-old", "before_import_script": "table.limit(1)"}
		script = {"before_import_script": "__import__('os')"}
		for doctype, method, user, fields in (
			(TABLE, "validate", NORTH, {"name": "t-new", **script}),
			(TABLE, "import_to_warehouse", "Administrator", {"name": "t-old"}),
			(IMPORT_JOB, "validate", "Administrator", {"name": "job", "script": "table.insert({})"}),
			(IMPORT_JOB, "enqueue", "Administrator", {"name": "job"}),
			(IMPORT_JOB, "bulk_enqueue", "Administrator", {"name": "job"}),
			(TEAM, "validate", "Administrator", {"name": "Ops", "team_permissions": [{"table_restrictions": "__import__('os')"}]}),
			(TEAM, "validate", "Administrator", {"name": "Ops", "team_permissions": [{"table_restrictions": "t1.op()"}]}),
			# The same order in the other types: the check runs before the Insights validate.
			(QUERY, "validate", NORTH, {**NATIVE, "name": "q-new"}),
			(CHART, "validate", NORTH, {"name": "c-new", "run_as_owner": 1}),
			(DASHBOARD, "validate", NORTH, {"name": "d-new", "visibility": "Public"}),
			(SOURCE, "validate", NORTH, {"name": "warehouse", "host": "db.example.test"}),
			(ALERT, "validate", "Administrator", {"name": "daily"}),
		):
			with self.subTest(doctype=doctype, method=method, fields=fields), self.refused():
				self.harness.run(doctype, method, user, fields)
		self.assertEqual(self.harness.ran, [])
		for form in ({"doctype": TABLE, "name": "t-old", "fieldname": "before_import_script", "value": "table"},
			{"doc": {"doctype": IMPORT_JOB, "name": "job", "script": "x = 1"}}):
			with self.subTest(form=form), self.refused():
				self.harness.request(NORTH, "/api/method/frappe.client.save" if "doc" in form
					else "/api/method/frappe.client.set_value", form)
		self.harness.run(TABLE, "validate", NORTH, {"name": "t-clean"})
		self.harness.run(TEAM, "validate", "Administrator", {"name": "Ops", "team_permissions": [
			{"table_restrictions": 'status == "Open"'}, {"table_restrictions": None}]})
		self.assertEqual(self.harness.ran, [(TABLE, "validate"), (TEAM, "validate")])

	def test_c_a_scheduled_import_job_cannot_run_its_script(self) -> None:
		# `run_scheduled_imports` queues only enabled jobs, and `execute_table_import_job` asks the job's data
		# source for its API client before `safe_exec` (`insights_table_import_job.py:161,197`).
		records = self.harness.site.records
		records[(IMPORT_JOB, "nightly")] = {"name": "nightly", "enabled": 1, "script": "table.insert({})"}
		records[(TABLE, "t-old")] = {"name": "t-old", "before_import_script": "table.limit(1)"}
		self.adapter.close_saved_content()
		self.assertEqual(records[(IMPORT_JOB, "nightly")], {"name": "nightly", "enabled": 0, "script": ""})
		self.assertIsNone(records[(TABLE, "t-old")]["before_import_script"])
		# REST sources are closed, so `get_api_client` refuses every source, even a `Site DB` row altered in DB.
		records[(SOURCE, "Site DB")] = {"name": "Site DB", "is_site_db": 1, "type": "REST API"}
		for user, fields in (
			("Administrator", {"name": "rest", "type": "REST API", "api_base_url": "https://api.example.test"}),
			("Administrator", records[(SOURCE, "Site DB")]),
			("Administrator", {"name": "Site DB", "is_site_db": 1}),
			(NORTH, {"name": "Site DB", "is_site_db": 1}),
		):
			with self.subTest(user=user, fields=fields), self.refused():
				self.harness.run(SOURCE, "get_api_client", user, fields)
		self.assertEqual(self.harness.ran, [])

	def test_c_warehouse_import_via_get_ibis_table_refuses_saved_script_in_db(self) -> None:
		# `WarehouseTable.get_ibis_table` queues an import without `import_to_warehouse` (`data_warehouse.py:599`),
		# and the job reads `before_import_script` from DB and calls `ds.get_ibis_table(table_name)` (`:679,924`)
		# before `_apply_before_import_script` (`:935-941`).
		key = lambda table: hashlib.md5(f"Site DB{table}".encode(), usedforsecurity=False).hexdigest()[:10]  # noqa: E731
		records = self.harness.site.records
		records[(SOURCE, "Site DB")] = {"name": "Site DB", "is_site_db": 1}
		records[(TABLE, key("tabSales Order"))] = {
			"name": key("tabSales Order"), "data_source": "Site DB", "table": "tabSales Order",
			"before_import_script": "table.limit(1)",
		}
		records[(TABLE, key("tabClean"))] = {
			"name": key("tabClean"), "data_source": "Site DB", "table": "tabClean", "before_import_script": "",
		}
		for user in ("Administrator", NORTH):
			with self.subTest(user=user), self.assertRaises(self.adapter.SqlRefusedError):
				self.harness.run(SOURCE, "get_ibis_table", user, {"name": "Site DB", "is_site_db": 1}, "tabSales Order")
		self.assertEqual(self.harness.ran, [])
		self.harness.run(SOURCE, "get_ibis_table", "Administrator", {"name": "Site DB", "is_site_db": 1}, "tabClean")
		self.harness.run(SOURCE, "get_ibis_table", NORTH, {"name": "Site DB", "is_site_db": 1}, "tabUnlisted")
		self.assertEqual(self.harness.ran, [(SOURCE, "get_ibis_table"), (SOURCE, "get_ibis_table")])

	def test_b_overridden_methods_match_insights_http_exposure(self) -> None:
		# Insights v3.52.2 exposes only these five overridden methods via `run_doc_method`, all POST-only.
		insights_http = {
			(TABLE, "import_to_warehouse"): ("POST",),
			(IMPORT_JOB, "enqueue"): ("POST",),
			(IMPORT_JOB, "bulk_enqueue"): ("POST",),
			(ALERT, "send_alert"): ("POST",),
			(ALERT, "test_alert"): ("POST",),
		}
		frappe = self.harness.frappe
		expose = frappe.__dict__["whitelist"]
		checked = set()
		for doctype, entries in self.harness.hook_values["extend_doctype_class"].items():
			guards = [frappe.get_attr(entry) for entry in entries if entry.startswith(ADAPTER + ".")]
			if not guards:
				continue
			methods = {
				name for guard in guards for base in guard.__mro__ if base.__module__ == ADAPTER
				for name, member in base.__dict__.items() if callable(member)
			}
			upstream_body = {}
			for name in methods:
				fn = lambda doc: None  # noqa: E731
				if (doctype, name) in insights_http:
					fn = expose(methods=list(insights_http[(doctype, name)]))(fn)
				upstream_body[name] = fn
			upstream = type("Upstream", (), upstream_body)
			extended = type("Extended", (*guards, upstream), {})
			for name in sorted(methods):
				checked.add((doctype, name))
				top_fn = getattr(extended, name)
				base_fn = getattr(upstream, name)
				with self.subTest(doctype=doctype, method=name):
					self.assertEqual(top_fn in frappe.whitelisted, base_fn in frappe.whitelisted)
					self.assertEqual(top_fn in frappe.guest_methods, base_fn in frappe.guest_methods)
					self.assertEqual(
						frappe.allowed_http_methods_for_whitelisted_func.get(top_fn),
						frappe.allowed_http_methods_for_whitelisted_func.get(base_fn),
					)
		self.assertTrue(set(insights_http).issubset(checked))
		# Clean table import succeeds via `run_doc_method` with no extra `None` argument, and GET or script fails.
		self.harness.site.records[(TABLE, "t-old")] = {"name": "t-old", "before_import_script": "table.limit(1)"}
		self.harness.run_doc_method(TABLE, "import_to_warehouse", NORTH, {"name": "t-clean"})
		self.assertEqual(self.harness.ran, [(TABLE, "import_to_warehouse")])
		with self.refused():
			self.harness.run_doc_method(TABLE, "import_to_warehouse", NORTH, {"name": "t-clean"}, http_method="GET")
		with self.assertRaises(self.adapter.SqlRefusedError):
			self.harness.run_doc_method(TABLE, "import_to_warehouse", NORTH, {"name": "t-old"})

	def test_b_a_number_named_invitation_passes(self) -> None:
		# Insights User Invitation, Table Link v3 and Resource Permission are autoincrement: their names are numbers.
		for doctype in ("Insights User Invitation", "Insights Table Link v3", "Insights Resource Permission"):
			with self.subTest(doctype=doctype):
				self.harness.request(NORTH, "/api/method/frappe.client.get", {"doctype": doctype, "name": 7}, "GET")
		self.harness.site.records[(QUERY, "7")] = dict(NATIVE, name="7")
		with self.refused():
			self.harness.request(NORTH, "/api/method/frappe.client.get", {"doctype": QUERY, "name": 7}, "GET")

	def access_hooks(self):
		"""`access.hooks` with its other rules left open, so only the Insights decision counts."""
		open_rules = SimpleNamespace(is_governed=lambda doctype: False, list_criterion=lambda *a: None)
		stand_ins = {"platform_core.access.data_package": SimpleNamespace(),
			"platform_core.access.files": SimpleNamespace(FILE="File"),
			"platform_core.access.reports": SimpleNamespace(PREPARED_REPORT="Prepared Report"),"platform_core.access.rules": open_rules, "pypika": SimpleNamespace(),
			"pypika.terms": SimpleNamespace(Criterion=None),
			"platform_core.access.engine": SimpleNamespace(never=lambda: "never", list_criterion=lambda *a: None),
			"platform_core.access.raven_access": SimpleNamespace(record_closed=lambda *a: False)}
		identity = sys.modules["platform_core.identity.api"]
		identity.is_support_operator = lambda user: False
		identity.support_allowed_record_names = identity.support_record_allowed = None
		patcher = patch.dict(sys.modules, stand_ins)
		patcher.start()
		self.addCleanup(patcher.stop)
		sys.modules.pop("platform_core.access.hooks", None)
		return importlib.import_module("platform_core.access.hooks")


if __name__ == "__main__":
	unittest.main()
