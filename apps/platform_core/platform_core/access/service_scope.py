# SPDX-License-Identifier: MIT
"""CC-176: a service account runs only the operations in its allowlist.

A service account is a site user that a program uses with an API key. The site settings list
each service account under `service_account_scopes`:

	"service_account_scopes": {
		"report-service@example.test": {"site": "a.example.test", "operations": ["ToDo:read"]}
	}

The check runs as an auth hook, after Frappe and the credential hooks name the request user.
It changes nothing for a user who is not in the list.

For a listed user the rules are:

1. The entry must name the current site. An entry copied from another site or from the shared
   bench settings opens nothing.
2. The request must map to one operation code. A record request maps to `<DocType>:<ptype>`,
   for example `ToDo:read` or `ToDo:delete`. A method call maps to its dotted method name.
3. The operation code must be in the entry's `operations` list. Anything else is refused with 403
   before Frappe runs the request.

A malformed entry opens nothing. The check never widens the user's own record permissions.
A record request that also runs a document method or reads linked records has no operation code.
Methods that run another method named in the request, such as `upload_file`, never get a code.

The hook must stay after every credential hook that sets the request user. Frappe joins the
`auth_hooks` lists of all apps in install order. An app installed later that sets the user in its
own auth hook must call `check_request` itself.
"""

from typing import NoReturn

import frappe
from frappe.api import API_URL_MAP, v1, v2
from werkzeug.exceptions import HTTPException

CONFIG_KEY = "service_account_scopes"

# Record endpoints of the REST API, mapped to the permission type they use.
_RECORD_ENDPOINTS = {
	v1.document_list: "read",
	v1.read_doc: "read",
	v1.create_doc: "create",
	v1.update_doc: "write",
	v1.delete_doc: "delete",
	v2.document_list: "read",
	v2.read_doc: "read",
	v2.count: "read",
	v2.create_doc: "create",
	v2.update_doc: "write",
	v2.delete_doc: "delete",
}
# Record request fields that make Frappe run more than the named record operation.
# `run_method` runs a document method from a read request. `expand` and `expand_links` read linked records.
_WIDENING_FIELDS = ("run_method", "expand", "expand_links")
# Methods that run another method named in the request. Listing one would open every method.
_DISPATCH_METHODS = frozenset(
	(
		"upload_file",
		"frappe.handler.upload_file",
		"run_doc_method",
		"frappe.handler.run_doc_method",
		"runserverobj",
		"frappe.desk.form.run_method.runserverobj",
	)
)


class ServiceAccountScope:
	"""The service account list of one site. The settings come in through the constructor."""

	def __init__(self, site: str, settings: object):
		self.site = site
		self.settings = settings if isinstance(settings, dict) else {}

	def covers(self, user: str) -> bool:
		return isinstance(user, str) and user in self.settings

	def allows(self, user: str, operation: str | None) -> bool:
		"""True only when the entry belongs to this site and lists the operation."""
		entry = self.settings.get(user)
		if not isinstance(entry, dict) or not operation:
			return False
		site = entry.get("site")
		operations = entry.get("operations")
		if not isinstance(site, str) or site != self.site:
			return False
		if not isinstance(operations, list):
			return False
		return any(isinstance(code, str) and code == operation for code in operations)


def operation_code(request, form: dict | None = None) -> str | None:
	"""Return the operation code of a request, or None when it has none."""
	form = form or {}
	command = form.get("cmd")
	if command:
		return _method_code(command, legacy=True)
	if not request.path.startswith("/api/"):
		return None
	try:
		endpoint, arguments = API_URL_MAP.bind_to_environ(request.environ).match()
	except HTTPException:
		return None
	ptype = _RECORD_ENDPOINTS.get(endpoint)
	if ptype:
		if any(field in form for field in _WIDENING_FIELDS):
			return None
		return f"{arguments['doctype']}:{ptype}"
	if endpoint is v1.handle_rpc_call:
		return _method_code(arguments["method"].split("/", 1)[0], legacy=True)
	if endpoint is v2.handle_rpc_call and not arguments.get("doctype"):
		return _method_code(arguments["method"])
	return None


def _method_code(method: object, *, legacy: bool = False) -> str | None:
	if not isinstance(method, str) or not method:
		return None
	if not legacy and "." not in method:
		return None
	# The allowlist names the function that really runs, so an alias cannot widen it.
	resolved = frappe.override_whitelisted_method(method)
	if method in _DISPATCH_METHODS or resolved in _DISPATCH_METHODS:
		return None
	return resolved


def current_scope() -> ServiceAccountScope:
	return ServiceAccountScope(frappe.local.site, frappe.conf.get(CONFIG_KEY))


def check_request() -> None:
	"""Auth hook. Refuses a listed service account's request outside its allowlist."""
	request = getattr(frappe.local, "request", None)
	if request is None or request.method == "OPTIONS":
		return
	user = frappe.session.user
	scope = current_scope()
	if not scope.covers(user):
		return
	if not scope.allows(user, operation_code(request, frappe.form_dict)):
		_refuse()


def _refuse() -> NoReturn:
	frappe.throw(
		frappe._(
			"This service account is not allowed to run this operation.", context="platform_core.access"
		),
		frappe.PermissionError,
	)
