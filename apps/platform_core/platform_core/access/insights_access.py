# SPDX-License-Identifier: MIT
"""Insights follows the record and field permissions of Corecore (CC-P434, docs/decisions/0050-insights-trial.md).

Insights v3.52.2 is a separate app of the trial site. Its code is not copied here and the core does
not require it. The source of v3.52.2 shows where it already obeys the core:

- Rows. `insights_table_v3.get_permission_query` reads a site table through `frappe.get_list(...,
  user=user, run=False)`. Frappe adds the `permission_query_conditions` of `access.hooks`, so a
  reader gets only the rows the company, user and record rules allow.
- Fields. `insights_table_v3.get_permitted_columns_for_table` reads `frappe.model.get_permitted_fields`.
  `access.field_level` hides a field with its permission level, so the field is not in the list.

Three Insights paths do not obey them. This thin adapter closes them:

1. Written SQL. A native query, a SQL step, a SQL column, a script and an expression that calls
   `.sql` read tables directly. Every request and every save that carries one is refused.
2. "Run as owner". Such a chart shows the owner's rows to every reader, and a Public chart needs it.
   Both are refused, so each reader sees only their own rows on a shared dashboard.
3. Other data sources. An outside database or an uploaded file has no Corecore permission and may
   cross the tenant boundary. Only the site database ("Site DB") is a data source.

Same session. Members are Website Users (G-16). `method_allowed`, a `website_user_method_checks`
entry, lets an active member with an Insights role call Insights methods and the generic record
methods on Insights document types with the panel cookie. `apply_settings` removes Desk access
from the Insights roles, so idpass may give them to Website Users.
"""

from __future__ import annotations

import ast
import json
import re

import frappe
from frappe import _

from platform_core.identity import api as identity_api

INSIGHTS_APP = "insights"
INSIGHTS_ROLES = ("Insights User", "Insights Admin")
DOCTYPE_PREFIX = "Insights "
SITE_DB = "Site DB"
EXEMPT_USERS = frozenset({"", "Guest", "Administrator"})
METHOD_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
RECORD_PREFIXES = ("/api/resource/", "/api/v1/resource/", "/api/v2/document/")
# Operation types of Insights v3.52.2 that run written SQL or Python on the connection.
SQL_OPERATIONS = frozenset({"sql", "sql_column", "code"})
SQL_FLAGS = ("is_native_query", "is_script_query")
# Generic Frappe methods the Insights web client calls. They pass only on an Insights document type.
RECORD_METHODS = frozenset(
	{
		"frappe.client.get",
		"frappe.client.get_list",
		"frappe.client.get_count",
		"frappe.client.get_value",
		"frappe.client.insert",
		"frappe.client.save",
		"frappe.client.set_value",
		"frappe.client.delete",
		"frappe.client.rename_doc",
		"frappe.handler.run_doc_method",
		"frappe.desk.reportview.get_count",
	}
)
CONTEXT = "platform_core.access"
_SQL_CALL = re.compile(r"\.\s*sql\s*\(")


class SqlRefusedError(frappe.PermissionError):
	"""Insights may not run written SQL on a Corecore site."""


def is_insights_doctype(doctype: object) -> bool:
	return isinstance(doctype, str) and doctype.startswith(DOCTYPE_PREFIX)


def _parsed(raw):
	if isinstance(raw, str) and raw[:1] in "[{":
		try:
			return json.loads(raw)
		except ValueError:
			return raw
	return raw


def _expression_runs_sql(text: str) -> bool:
	try:
		tree = ast.parse(text)
	except SyntaxError:
		return bool(_SQL_CALL.search(text))
	return any(isinstance(node, ast.Attribute) and node.attr == "sql" for node in ast.walk(tree))


def carries_sql(content, depth: int = 0) -> bool:
	"""True when `content`, a request form or a saved field, holds written SQL or a script."""
	node = _parsed(content)
	if depth > 40:
		# A deeper nesting than any Insights document is refused, not skipped.
		return True
	if isinstance(node, dict):
		if node.get("type") in SQL_OPERATIONS or node.get("raw_sql"):
			return True
		if any(_truthy(node.get(flag)) for flag in SQL_FLAGS):
			return True
		expression = node.get("expression")
		if isinstance(expression, str) and _expression_runs_sql(expression):
			return True
		return any(carries_sql(child, depth + 1) for child in node.values())
	if isinstance(node, list):
		return any(carries_sql(child, depth + 1) for child in node)
	return False


def _truthy(flag) -> bool:
	return flag not in (None, "", 0, "0", False, "false")


def refuse_sql() -> None:
	frappe.throw(_("Insights cannot run written SQL on this site.", context=CONTEXT), SqlRefusedError)


def _form_doctypes(form: dict) -> list:
	doctypes = [form.get("doctype"), form.get("dt")]
	for key in ("doc", "docs"):
		parsed = _parsed(form.get(key))
		if isinstance(parsed, dict):
			doctypes.append(parsed.get("doctype"))
	return doctypes


def is_insights_request(path: str, form: dict) -> bool:
	"""True for an Insights method, an Insights record or a generic call on an Insights type."""
	path = path or ""
	for prefix in RECORD_PREFIXES:
		if path.startswith(prefix) and is_insights_doctype(path[len(prefix) :].partition("/")[0]):
			return True
	methods = [path[len(prefix) :] for prefix in METHOD_PREFIXES if path.startswith(prefix)]
	methods.append(form.get("cmd"))
	for method in methods:
		if isinstance(method, str) and (
			method.startswith(INSIGHTS_APP + ".")
			or frappe.override_whitelisted_method(method).startswith(INSIGHTS_APP + ".")
		):
			return True
	return any(is_insights_doctype(doctype) for doctype in _form_doctypes(form))


def guard_request() -> None:
	"""`auth_hooks` entry: an Insights request that carries written SQL is refused for every user."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	form = frappe.form_dict
	if is_insights_request(getattr(request, "path", "") or "", form) and carries_sql(dict(form)):
		refuse_sql()


def validate_query(doc, method=None) -> None:
	"""`Insights Query v3` validate: a saved query never holds written SQL or a script."""
	if carries_sql({"operations": doc.get("operations"), **{flag: doc.get(flag) for flag in SQL_FLAGS}}):
		refuse_sql()


def validate_chart(doc, method=None) -> None:
	"""`Insights Chart v3` validate: each reader sees their own rows, and no chart holds SQL."""
	if _truthy(doc.get("run_as_owner")) or doc.get("visibility") == "Public":
		frappe.throw(
			_("A chart runs with the permissions of each reader. It cannot run as its owner.", context=CONTEXT),
			frappe.PermissionError,
		)
	if carries_sql(doc.get("config")):
		refuse_sql()


def validate_dashboard(doc, method=None) -> None:
	"""`Insights Dashboard v3` validate: a guest has no company permission, so no dashboard is Public."""
	if doc.get("visibility") == "Public":
		frappe.throw(_("A dashboard cannot be public on this site.", context=CONTEXT), frappe.PermissionError)


def validate_data_source(doc, method=None) -> None:
	"""`Insights Data Source v3` validate: only the site database, where Corecore permissions apply."""
	if not _truthy(doc.get("is_site_db")):
		frappe.throw(
			_("Only the site database can be an Insights data source.", context=CONTEXT), frappe.PermissionError
		)


def _dotted_name(target) -> str:
	module = getattr(target, "__module__", None)
	name = getattr(target, "__qualname__", None) or getattr(target, "__name__", None)
	return f"{module}.{name}" if isinstance(module, str) and isinstance(name, str) else ""


def method_allowed(target) -> bool:
	"""Website User allowlist addition for Insights. Insights and the record hooks still check permissions."""
	user = frappe.session.user
	if not user or user in EXEMPT_USERS or not identity_api.is_site_member(user):
		return False
	if not set(INSIGHTS_ROLES) & set(frappe.get_roles(user)):
		return False
	name = _dotted_name(target)
	if name.startswith(INSIGHTS_APP + "."):
		return True
	return name in RECORD_METHODS and any(is_insights_doctype(doctype) for doctype in _form_doctypes(frappe.form_dict))


def apply_settings(app_name: str | None = None) -> None:
	"""After the Insights install and every migration: the Insights roles get no Desk access."""
	if app_name not in (None, INSIGHTS_APP) or INSIGHTS_APP not in frappe.get_installed_apps():
		return
	for name in INSIGHTS_ROLES:
		if not frappe.db.exists("Role", name):
			continue
		role = frappe.get_doc("Role", name)
		if role.desk_access:
			# A save, not a column write: Frappe then sets the user type of the role's users again.
			role.desk_access = 0
			role.save()
