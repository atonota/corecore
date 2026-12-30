# SPDX-License-Identifier: MIT
"""Insights follows the record and field permissions of Corecore (CC-P434, docs/decisions/0051-insights-trial.md).

Insights v3.52.2 is a separate app of the trial site. Its code is not copied here and the core does
not require it. The source of v3.52.2 shows where it already obeys the core:

- Rows. `insights_table_v3.apply_user_permissions` filters every site table, stored or live, through
  `frappe.get_list(..., user=user, run=False)`. Frappe adds the `permission_query_conditions` of
  `access.hooks`, so a reader gets only the rows the company, user and record rules allow.
- Fields. `insights_table_v3.get_permitted_columns_for_table` reads `frappe.model.get_permitted_fields`.
  `access.field_level` hides a field with its permission level, so the field is not in the list.

Four Insights paths do not obey them. This thin adapter closes them:

1. Written SQL. A native query, a SQL step, a SQL column, a script and an expression outside the
   allowed functions and columns read tables directly. Every request and every save that carries one
   is refused. A structured field that does not parse is refused too.
2. "Run as owner". Such a chart shows the owner's rows to every reader, and a Public chart needs it.
   Both are refused, so each reader sees only their own rows on a shared dashboard.
3. Other data sources. An outside database or an uploaded file has no Corecore permission and may
   cross the tenant boundary. Only the site database ("Site DB"), with no connection field, is a source.
4. Alerts. An alert runs as its author and mails the rows to any address. Alerts are refused.

Same session. Members are Website Users (G-16). `method_allowed`, a `website_user_method_checks`
entry, lets an active member with an Insights role call Insights methods and the generic record
methods when every document type the call names is an Insights type. `apply_settings` removes Desk
access from the Insights roles, so idpass may give them to Website Users.
"""

from __future__ import annotations

import ast
import importlib
import json

import frappe
from frappe import _

from platform_core.identity import api as identity_api

INSIGHTS_APP = "insights"
# The reviewed version (deploy/parity/release.env). Any other version is closed, not trusted.
INSIGHTS_VERSION = "3.52.2"
INSIGHTS_ROLES = ("Insights User", "Insights Admin")
# The document types of Insights v3.52.2. The removed v2 types ("Insights Query") are not in it.
INSIGHTS_DOCTYPES = frozenset(
	{
		"Insights Alert", "Insights Alert Query", "Insights Chart v3", "Insights Dashboard Chart v3",
		"Insights Dashboard v3", "Insights Data Source v3", "Insights Folder", "Insights Query Execution Log",
		"Insights Query Reference", "Insights Query v3", "Insights Query Variable",
		"Insights Resource Permission", "Insights Secret Key", "Insights Settings",
		"Insights Table Import Job", "Insights Table Import Log", "Insights Table Link v3",
		"Insights Table v3", "Insights Team", "Insights Team Member", "Insights Upgrade Item",
		"Insights User Invitation", "Insights Workbook",
	}
)
SITE_DB = "Site DB"
# Fields of `Insights Data Source v3` that point a source at another database or service.
CONNECTION_FIELDS = (
	"host", "port", "database_name", "username", "password", "connection_string", "schema", "ssl_ca",
	"bigquery_project_id", "bigquery_dataset_id", "bigquery_service_account_key", "http_headers",
	"api_base_url", "api_token", "api_username", "api_password", "api_custom_headers", "is_ducklake",
	"enable_stored_procedure_execution",
)
EXEMPT_USERS = frozenset({"", "Guest", "Administrator"})
RECORD_PREFIXES = ("/api/resource/", "/api/v1/resource/", "/api/v2/document/", "/api/v2/method/")
# Operation types of Insights v3.52.2 that run written SQL or Python on the connection.
SQL_OPERATIONS = frozenset({"sql", "sql_column", "code"})
# The operation types of v3.52.2 (`ibis_utils.IbisQueryBuilder.perform_operation`) that run no written
# SQL. An operation of any other type is refused. `custom_operation` runs only a checked expression.
OPERATIONS = frozenset(
	"""source join union filter filter_group select rename remove mutate cast summarize order_by limit
	pivot_wider custom_operation""".split()
)
CHART, DASHBOARD, QUERY = "Insights Chart v3", "Insights Dashboard v3", "Insights Query v3"
SOURCE, ALERT = "Insights Data Source v3", "Insights Alert"
# Request fields that name a saved Insights record, and its document type.
REFERENCE_FIELDS = {"query": QUERY, "query_name": QUERY, "chart": CHART, "chart_name": CHART, "dashboard": DASHBOARD}
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH"})
# At most this many saved records are checked for one request; more is refused, not skipped.
MAX_REFERENCES = 50
SQL_FLAGS = ("is_native_query", "is_script_query")
# Fields that hold JSON. A value that does not parse is refused, never skipped.
STRUCTURED_FIELDS = frozenset({"doc", "docs", "document", "operations", "config"})
# Form fields that name a document type, and the documents whose `doctype` and `parenttype` count.
DOCTYPE_FIELDS = ("doctype", "dt", "parenttype")
DOCUMENT_FIELDS = ("doc", "docs", "document")
# Generic Frappe methods the Insights web client calls, and the fields each reads its document type from.
RECORD_METHODS = {
	"frappe.client.get": ("doctype", "parent"),
	"frappe.client.get_list": ("doctype", "parent"),
	"frappe.client.get_count": ("doctype",),
	"frappe.client.get_value": ("doctype", "parent"),
	"frappe.client.insert": ("doc",),
	"frappe.client.save": ("doc",),
	"frappe.client.set_value": ("doctype",),
	"frappe.client.delete": ("doctype",),
	"frappe.client.rename_doc": ("doctype",),
	"frappe.handler.run_doc_method": ("docs", "dt"),
	"frappe.api.v2.run_doc_method": ("document",),
	"frappe.desk.reportview.get_count": ("doctype",),
}
# The functions of `insights.insights.doctype.insights_data_source_v3.ibis.functions` in v3.52.2.
EXPRESSION_FUNCTIONS = frozenset(
	"""count count_if min max sum avg median group_concat distinct_count sum_if distinct_count_if is_in
	is_not_in is_set is_not_set is_between is_not_between if_else one_if case cases abs round floor ceil
	lower upper concat replace find substring contains not_contains starts_with ends_with length textsplit
	json_value json_extract normalize_json year quarter month week_of_year day_of_year day_of_week day_name
	day hour minute second microsecond format_date date_diff time_diff date_add date_sub within now today
	to_inr to_usd literal constant row_number coalesce if_null null_if asc desc previous_value next_value
	previous_period_value next_period_value percentage_change is_first_row is_last_row filter_first_row
	create_buckets week_start month_start quarter_start year_start fiscal_year_start pad_number""".split()
)
# The `ibis` names v3.52.2 puts in the expression context (`ibis.utils.get_functions`), without the joins.
IBIS_FUNCTIONS = frozenset(
	"""asc cases coalesce cume_dist date dense_rank desc greatest ifelse interval least literal now ntile
	null and_ or_ percent_rank pi random rank row_number time timestamp today""".split()
)
# Column methods an expression may call, such as `amount.round(2)`.
COLUMN_METHODS = frozenset(
	"""abs between cast ceil contains date day endswith fill_null floor hour isin isnull lower max mean
	min minute month notin notnull nunique round second startswith strip substr sum truncate upper year
	length count""".split()
)
# The tables an expression reads columns from: the query and the other table of a join.
EXPRESSION_TABLES = frozenset({"t1", "t2"})
# Names that reach the backend, run the query or read and write files. No column may carry them.
BACKEND_NAMES = frozenset(
	"""op source raw_sql sql con get_backend set_backend connect register cache release visualize execute
	compile preview""".split()
)
IO_PREFIXES = ("read_", "to_", "from_")
EXPRESSION_NODES = (
	ast.Expression, ast.Module, ast.Expr, ast.Load, ast.Constant, ast.Name, ast.Attribute, ast.Call,
	ast.keyword, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Subscript, ast.List,
	ast.Tuple, ast.operator, ast.unaryop, ast.boolop, ast.cmpop,
)
# Undotted `cmd` names that `frappe.handler` resolves itself.
LEGACY_METHODS = {"run_doc_method": "frappe.handler.run_doc_method"}
CONTEXT = "platform_core.access"


class SqlRefusedError(frappe.PermissionError):
	"""Insights may not run written SQL on a Corecore site."""


class _Unparsed:
	"""A structured field that is not JSON."""


UNPARSED = _Unparsed()


def is_insights_doctype(doctype: object) -> bool:
	return isinstance(doctype, str) and doctype in INSIGHTS_DOCTYPES


def _parsed(raw):
	"""The JSON value of `raw`. A string that is not JSON stays a string."""
	if isinstance(raw, str):
		text = raw.strip()
		if text[:1] in ("[", "{"):
			try:
				return json.loads(text)
			except ValueError:
				return raw
	return raw


def _structured(raw):
	"""The value of a structured field: a dict, a list, None, or `UNPARSED`."""
	if raw is None or raw == "":
		return None
	node = _parsed(raw)
	return node if isinstance(node, dict | list) else UNPARSED


def _is_column(name: str) -> bool:
	return (
		name.isidentifier()
		and not name.startswith(("_", *IO_PREFIXES))
		and name not in EXPRESSION_FUNCTIONS | BACKEND_NAMES
	)


def _attribute_allowed(node: ast.Attribute) -> bool:
	base = node.value
	if isinstance(base, ast.Name) and base.id == "ibis":
		return node.attr in IBIS_FUNCTIONS
	if isinstance(base, ast.Name) and base.id in EXPRESSION_TABLES:
		# `t1.amount` reads a column; a table method could reach the backend.
		return _is_column(node.attr) and node.attr not in COLUMN_METHODS
	return node.attr in COLUMN_METHODS


def expression_allowed(text: str) -> bool:
	"""True when `text` calls only the allowed functions and reads only columns."""
	try:
		tree = ast.parse(text.strip(), mode="eval")
	except (SyntaxError, ValueError):
		return False
	called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
	for node in ast.walk(tree):
		if not isinstance(node, EXPRESSION_NODES):
			return False
		if isinstance(node, ast.Name):
			if node.id in ("ibis", *EXPRESSION_TABLES):
				continue
			if id(node) in called and node.id not in EXPRESSION_FUNCTIONS:
				return False
			if id(node) not in called and not _is_column(node.id):
				return False
		elif isinstance(node, ast.Attribute) and not _attribute_allowed(node):
			return False
		elif isinstance(node, ast.Call) and not isinstance(node.func, ast.Name | ast.Attribute):
			return False
	return True


def carries_sql(content, depth: int = 0) -> bool:
	"""True when `content`, a request form or a saved field, holds written SQL, a script or bad JSON."""
	node = _parsed(content)
	if depth > 40:
		# A deeper nesting than any Insights document is refused, not skipped.
		return True
	if isinstance(node, dict):
		if node.get("type") in SQL_OPERATIONS or node.get("raw_sql"):
			return True
		if any(_truthy(node.get(flag)) for flag in SQL_FLAGS):
			return True
		if "operations" in node and not _operations_allowed(_structured(node["operations"])):
			return True
		source = node.get("data_source")
		if isinstance(source, str) and source != SITE_DB:
			# A table of another data source has no Corecore permission.
			return True
		expression = node.get("expression")
		if isinstance(expression, str) and not expression_allowed(expression):
			return True
		for key in STRUCTURED_FIELDS & node.keys():
			if _structured(node[key]) is UNPARSED:
				return True
		return any(carries_sql(child, depth + 1) for child in node.values())
	if isinstance(node, list):
		return any(carries_sql(child, depth + 1) for child in node)
	return False


def _operations_allowed(operations) -> bool:
	if operations is None:
		return True
	if not isinstance(operations, list):
		return False
	return all(isinstance(step, dict) and step.get("type") in OPERATIONS for step in operations)


def _truthy(flag) -> bool:
	return flag not in (None, "", 0, "0", False, "false")


def refuse_sql() -> None:
	frappe.throw(_("Insights cannot run written SQL on this site.", context=CONTEXT), SqlRefusedError)


def form_doctypes(form: dict, fields=DOCTYPE_FIELDS + DOCUMENT_FIELDS) -> list | None:
	"""Every document type `fields` of the form name. None when a document field does not parse."""
	doctypes = []
	for key in fields:
		if key not in DOCUMENT_FIELDS:
			if form.get(key) not in (None, ""):
				doctypes.append(form.get(key))
			continue
		document = _structured(form.get(key))
		if document is UNPARSED or isinstance(document, list):
			return None
		if document:
			doctypes += [document.get(name) for name in ("doctype", "parenttype") if name in document]
	return doctypes


def _target_name(request, command) -> str:
	"""The dotted name of the method Frappe routes the request to, or "" when there is none.

	The same routing as `shell.native_metadata.resolve_request_target`, which `access` may not import.
	"""
	from frappe.api import API_URL_MAP, v1, v2
	from frappe.modules.utils import load_doctype_module
	from werkzeug.exceptions import HTTPException

	if isinstance(command, str) and command:
		return frappe.override_whitelisted_method(LEGACY_METHODS.get(command, command))
	try:
		endpoint, arguments = API_URL_MAP.bind_to_environ(request.environ).match()
	except HTTPException:
		# An unknown path has no method. Frappe answers it with its routing error.
		return ""
	if endpoint is v1.handle_rpc_call:
		return frappe.override_whitelisted_method(arguments["method"].split("/", 1)[0])
	if endpoint is v2.handle_rpc_call:
		method, doctype = arguments["method"], arguments.get("doctype")
		if doctype:
			try:
				method = load_doctype_module(doctype).__name__ + "." + method
			except (frappe.DoesNotExistError, ImportError):
				return ""
		return frappe.override_whitelisted_method(method)
	return _dotted_name(endpoint)


def is_insights_request(path: str, form: dict) -> bool:
	"""True for an Insights method or record, or a call that names any Insights type."""
	path = path or ""
	for prefix in RECORD_PREFIXES:
		if path.startswith(prefix) and is_insights_doctype(path[len(prefix) :].partition("/")[0]):
			return True
	target = _target_name(frappe.local.request, form.get("cmd"))
	names = [name for name in (target, form.get("cmd")) if isinstance(name, str)]
	if any(name.startswith(INSIGHTS_APP + ".") for name in names):
		return True
	doctypes = form_doctypes(form)
	if doctypes is None:
		# A generic record call whose document does not parse may name an Insights type.
		return any(name in RECORD_METHODS for name in names)
	return any(is_insights_doctype(doctype) for doctype in doctypes)


def version_supported() -> bool:
	"""True when the installed Insights is the reviewed version."""
	try:
		return getattr(importlib.import_module(INSIGHTS_APP), "__version__", None) == INSIGHTS_VERSION
	except ImportError:
		return False


def membership_closed(user: str | None) -> bool:
	"""True for a guest and a user without an active membership of the site's company."""
	if user == "Administrator":
		return False
	return not user or user == "Guest" or not identity_api.is_site_member(user)


def record_closed(doctype: object, user: str | None) -> bool:
	"""The record hooks close every Insights record to a user without an active membership."""
	return is_insights_doctype(doctype) and membership_closed(user)


def _refuse_closed_member() -> None:
	if membership_closed(frappe.session.user):
		frappe.throw(_("The page or record was not found.", context=CONTEXT), frappe.PermissionError)


def _record_path(path: str) -> tuple[str, str]:
	"""The document type and name of a record path, such as `/api/v2/document/<type>/<name>/method/x`."""
	for prefix in RECORD_PREFIXES[:3]:
		if path.startswith(prefix):
			doctype, _slash, rest = path[len(prefix) :].partition("/")
			return doctype, rest.partition("/")[0]
	return "", ""


def _documents(node, depth: int = 0):
	"""Every dict of a request form, the nested ones too."""
	node = _parsed(node)
	if depth > 40:
		return
	if isinstance(node, dict):
		yield node
		for child in node.values():
			yield from _documents(child, depth + 1)
	elif isinstance(node, list):
		for child in node:
			yield from _documents(child, depth + 1)


def _saved(doctype: str, name: str) -> dict:
	if not name or not frappe.db.exists(doctype, name):
		return {}
	doc = frappe.get_doc(doctype, name)
	return {key: doc.get(key) for key in ("name", "query", "operations", "run_as_owner", "visibility", "config",
		"is_site_db", *SQL_FLAGS, *CONNECTION_FIELDS)}


def check_request_documents(path: str, method: str, form: dict) -> None:
	"""Every Insights document a request carries passes the same check as its save, saved or not."""
	doctype, name = _record_path(path)
	if is_insights_doctype(doctype) and method in WRITE_METHODS:
		# A record write: the stored record with the request's changes.
		_validate(doctype, {**_saved(doctype, name), **form, "name": name or form.get("name")})
	for document in _documents(form):
		if _truthy(document.get("run_as_owner")) or document.get("visibility") == "Public":
			validate_chart(document)
		if is_insights_doctype(document.get("doctype")):
			_validate(document["doctype"], document)


def check_saved_references(path: str, form: dict) -> None:
	"""The saved records a request runs are checked again: content saved before this check, too."""
	pending = [_record_path(path), (form.get("dt"), form.get("dn")), (form.get("doctype"), form.get("name"))]
	for document in _documents(form):
		pending.append((document.get("doctype"), document.get("name")))
		pending += [(kind, document.get(key)) for key, kind in REFERENCE_FIELDS.items()]
	seen = set()
	while pending:
		doctype, name = pending.pop()
		if not (is_insights_doctype(doctype) and isinstance(name, str) and name) or (doctype, name) in seen:
			continue
		seen.add((doctype, name))
		if len(seen) > MAX_REFERENCES:
			refuse_sql()
		saved = _saved(doctype, name)
		if not saved:
			continue
		_validate(doctype, saved)
		# A chart runs its query, and a query runs the queries its operations read.
		pending += [(kind, nested.get(key)) for nested in _documents(saved) for key, kind in REFERENCE_FIELDS.items()]


def guard_request() -> None:
	"""`auth_hooks` entry: the Insights checks of each request, for every user and with a token too.

	A user without an active membership and a guest reach no Insights entry. Another Insights version
	is closed. Written SQL, and any Insights document the save checks refuse, are refused.
	"""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	form = dict(frappe.form_dict)
	path = getattr(request, "path", "") or ""
	if not is_insights_request(path, form):
		return
	_refuse_closed_member()
	if not version_supported():
		frappe.throw(_("This Insights version is not available on this site.", context=CONTEXT), frappe.PermissionError)
	if carries_sql(form):
		refuse_sql()
	check_request_documents(path, getattr(request, "method", "GET"), form)
	check_saved_references(path, form)


def validate_query(doc, method=None) -> None:
	"""`Insights Query v3` validate: a saved query never holds written SQL or a script."""
	_refuse_closed_member()
	if carries_sql({"operations": doc.get("operations"), **{flag: doc.get(flag) for flag in SQL_FLAGS}}):
		refuse_sql()


def validate_chart(doc, method=None) -> None:
	"""`Insights Chart v3` validate: each reader sees their own rows, and no chart holds SQL."""
	_refuse_closed_member()
	if _truthy(doc.get("run_as_owner")) or doc.get("visibility") == "Public":
		frappe.throw(
			_("A chart runs with the permissions of each reader. It cannot run as its owner.", context=CONTEXT),
			frappe.PermissionError,
		)
	if carries_sql({"config": doc.get("config")}):
		refuse_sql()


def validate_dashboard(doc, method=None) -> None:
	"""`Insights Dashboard v3` validate: a guest has no company permission, so no dashboard is Public."""
	_refuse_closed_member()
	if doc.get("visibility") == "Public":
		frappe.throw(_("A dashboard cannot be public on this site.", context=CONTEXT), frappe.PermissionError)


def validate_data_source(doc, method=None) -> None:
	"""`Insights Data Source v3` validate: only the site database, where Corecore permissions apply."""
	_refuse_closed_member()
	connected = any(_truthy(doc.get(field)) for field in CONNECTION_FIELDS)
	if doc.get("name") != SITE_DB or not _truthy(doc.get("is_site_db")) or connected:
		frappe.throw(
			_("Only the site database can be an Insights data source.", context=CONTEXT), frappe.PermissionError
		)


def validate_alert(doc, method=None) -> None:
	"""`Insights Alert` validate: an alert mails its author's rows to any address, so none is saved."""
	frappe.throw(_("Insights alerts are not available on this site.", context=CONTEXT), frappe.PermissionError)


VALIDATORS = {
	QUERY: validate_query, CHART: validate_chart, DASHBOARD: validate_dashboard,
	SOURCE: validate_data_source, ALERT: validate_alert,
}


def _validate(doctype: str, document: dict) -> None:
	validator = VALIDATORS.get(doctype)
	if validator:
		validator(document)


def _dotted_name(target) -> str:
	module = getattr(target, "__module__", None)
	name = getattr(target, "__qualname__", None) or getattr(target, "__name__", None)
	return f"{module}.{name}" if isinstance(module, str) and isinstance(name, str) else ""


def record_call_allowed(name: str, form: dict) -> bool:
	"""True when the generic method reads an Insights type, and every type the form names is one."""
	fields = RECORD_METHODS.get(name)
	if not fields:
		return False
	used = form_doctypes(form, fields)
	every = form_doctypes(form)
	if not used or every is None:
		return False
	return all(is_insights_doctype(doctype) for doctype in used + every)


def method_allowed(target) -> bool:
	"""Website User allowlist addition for Insights. Insights and the record hooks still check permissions."""
	user = frappe.session.user
	if not user or user in EXEMPT_USERS or membership_closed(user) or not version_supported():
		return False
	if not set(INSIGHTS_ROLES) & set(frappe.get_roles(user)):
		return False
	name = _dotted_name(target)
	if name.startswith(INSIGHTS_APP + "."):
		return True
	return record_call_allowed(name, dict(frappe.form_dict))


def close_saved_content() -> None:
	"""Content saved before these checks is closed. A query with SQL is refused when it runs."""
	closing = {
		CHART: lambda doc: {"run_as_owner": 0, "visibility": "Private"}
		if _truthy(doc.get("run_as_owner")) or doc.get("visibility") == "Public" else None,
		DASHBOARD: lambda doc: {"visibility": "Private"} if doc.get("visibility") == "Public" else None,
		ALERT: lambda doc: None if _truthy(doc.get("disabled")) else {"disabled": 1},
		SOURCE: lambda doc: None if _allowed(validate_data_source, doc) else {"status": "Inactive"},
	}
	for doctype, change in closing.items():
		for name in frappe.get_all(doctype, pluck="name"):
			values = change(frappe.get_doc(doctype, name))
			if values:
				frappe.db.set_value(doctype, name, values, update_modified=False)


def _allowed(validator, doc) -> bool:
	try:
		validator(doc)
	except frappe.PermissionError:
		return False
	return True


def apply_settings(app_name: str | None = None) -> None:
	"""After the Insights install and every migration: no Desk access, and old content closed."""
	if app_name not in (None, INSIGHTS_APP) or INSIGHTS_APP not in frappe.get_installed_apps():
		return
	close_saved_content()
	for name in INSIGHTS_ROLES:
		if not frappe.db.exists("Role", name):
			continue
		role = frappe.get_doc("Role", name)
		if role.desk_access:
			# A save, not a column write: Frappe then sets the user type of the role's users again.
			role.desk_access = 0
			role.save()
