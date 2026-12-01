"""White label: a guest who comes through the edge gets no answer from the built-in probe (AJA-5427).

The application framework answers its probe method to everyone. The answer is known for this
framework, so a visitor could learn what the site runs on. A guest who asks through the edge proxy
gets an empty 404 instead. A signed-in caller keeps the answer.

The container health check keeps the answer too: it calls the app server directly
(`deploy/compose/stack.yaml`), so its request has no forwarding header. The edge proxy always
writes `X-Forwarded-For` and drops the one a client sent (`deploy/tests/test_client_address.py`),
so a visitor cannot take the header away.
"""

import frappe
import frappe.handler
from frappe.api import API_URL_MAP, v1, v2
from frappe.core.doctype.server_script.server_script_utils import get_server_script_map
from frappe.modules.utils import load_doctype_module
from werkzeug.exceptions import HTTPException
from werkzeug.wrappers import Response

# A proxy in front of the app server writes one of these.
EDGE_HEADERS = ("X-Forwarded-For", "Forwarded")
GUESTS = (None, "", "Guest")
LOOKUP_ERRORS = (
	AttributeError,
	ImportError,
	KeyError,
	TypeError,
	ValueError,
	frappe.DoesNotExistError,
	frappe.PermissionError,
	frappe.ValidationError,
)


def after_auth() -> None:
	"""An `auth_hooks` entry. It runs after API keys and tokens named the user."""
	request = getattr(frappe.local, "request", None)
	if request is None or request.method == "OPTIONS" or frappe.session.user not in GUESTS:
		return
	if not any(name in request.headers for name in EDGE_HEADERS):
		return
	if any(is_probe(name) for name in _asked_methods(request)):
		# The guest session cookies are known for the framework as well, so they are not sent.
		if cookies := getattr(frappe.local, "cookie_manager", None):
			cookies.cookies.clear()
			cookies.to_delete.clear()
		# An empty body: the framework's own "not found" page would name the framework again.
		raise HTTPException(response=Response(status=404))


def is_probe(name) -> bool:
	"""True when the framework would run its probe function for this method name or address.

	The check follows the function, not the spelling: the same function answers under a short name,
	under its full name and under every module that imports it.
	"""
	if name is frappe.ping:
		return True
	if not isinstance(name, str):
		return False
	try:
		name = frappe.override_whitelisted_method(name)
		if name in get_server_script_map().get("_api", {}):
			return False
		# The framework looks a name without a dot up in its handler module.
		target = frappe.get_attr(name) if "." in name else getattr(frappe.handler, name, None)
	except LOOKUP_ERRORS:
		return False
	return target is frappe.ping


def _asked_methods(request) -> list:
	"""The method names of this request. The app server runs a "cmd" field before it reads the path.

	An address that is bound to the probe function itself gives that function instead of a name.
	"""
	names = [frappe.form_dict.get("cmd")]
	if not request.path.startswith("/api/"):
		return names
	try:
		endpoint, arguments = API_URL_MAP.bind_to_environ(request.environ).match()
		method = arguments.get("method")
		if endpoint is frappe.ping:
			# The second API version maps the short name straight to the function, with no name lookup.
			names.append(endpoint)
		elif endpoint is v1.handle_rpc_call:
			names.append(method.partition("/")[0])
		elif endpoint is v2.handle_rpc_call:
			if doctype := arguments.get("doctype"):
				method = f"{load_doctype_module(doctype).__name__}.{method}"
			# A trailing "/" is cut here too, so both API versions get the same answer.
			names.append(method.rstrip("/"))
	except (HTTPException, *LOOKUP_ERRORS):
		pass
	return names
