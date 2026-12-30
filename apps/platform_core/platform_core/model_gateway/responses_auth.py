# SPDX-License-Identifier: MIT
"""Bearer form of a Frappe user key, only on the Responses endpoint (CC-P372).

A Responses client such as Flow sends its key as `Authorization: Bearer <key>`.
The site gives the client a Frappe user key pair in the form `<api_key>:<api_secret>`.
The provider key of the gateway never leaves the server.
Frappe checks the pair as it checks `token <api_key>:<api_secret>`, so the user and the
user's roles stay the same. The hook acts only on POST requests to the Responses endpoint.
Only users that the site sets aside for Flow may use a bearer key. Such a user is refused on every
other path, so the same key pair cannot reach /api/resource or another method (CC-P372).
"""

import frappe

from platform_core.model_gateway.policy import BEARER_KEY_FLAG

ENDPOINT = "/api/method/platform_core.api.model.responses"
# The client appends this suffix to its base address. Frappe calls the method before the slash.
PATHS = frozenset({ENDPOINT, ENDPOINT + "/responses"})
FLAG = BEARER_KEY_FLAG
# Site config key. The endpoint stays closed unless the trial site sets it to JSON true.
SETTING = "model_gateway_responses_enabled"
# Site config key: JSON list of the users set aside for Flow. They may use only this endpoint.
USERS_SETTING = "model_gateway_responses_users"


def validate_api_key_secret(api_key, api_secret):
	"""Check the key pair with Frappe's own rule. It names the user or raises AuthenticationError."""
	# Loaded on use, so modules that import the gateway policy need no full Frappe install.
	from frappe.auth import validate_api_key_secret as frappe_check

	frappe_check(api_key, api_secret)


def enabled():
	"""Return True when this site opened the Responses endpoint. The default is closed."""
	return frappe.conf.get(SETTING) is True


def endpoint_users():
	"""Return the users that the site set aside for the Responses endpoint."""
	users = frappe.conf.get(USERS_SETTING)
	if not isinstance(users, list):
		return frozenset()
	return frozenset(user for user in users if isinstance(user, str))


def is_endpoint(request):
	"""Return True when the request is a POST to the Responses endpoint."""
	return request is not None and request.method == "POST" and request.path.rstrip("/") in PATHS


def has_cmd(request):
	"""Return True when the request carries a cmd value. Frappe would run that method as the user."""
	return "cmd" in request.args or "cmd" in request.form or "cmd" in frappe.form_dict


def authenticate_request():
	"""Name the user of a `Bearer <api_key>:<api_secret>` header. Any other request is left as is."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	if frappe.session.user in endpoint_users() and (has_cmd(request) or not is_endpoint(request)):
		# Frappe already named the user from a cookie, a token or a basic header. This user may not go
		# on. The check runs before the site setting and the scheme, so no credential form skips it.
		raise frappe.AuthenticationError
	if not is_endpoint(request) or not enabled():
		return
	scheme, _separator, credential = (frappe.get_request_header("Authorization") or "").partition(" ")
	api_key, separator, api_secret = credential.partition(":")
	if scheme.lower() != "bearer" or not separator:
		return
	if has_cmd(request):
		raise frappe.AuthenticationError
	if frappe.session.user not in ("", "Guest") or request.cookies.get("sid") not in (None, "", "Guest"):
		# One request carries one credential. A cookie and a bearer key together are refused.
		raise frappe.AuthenticationError
	# Frappe raises AuthenticationError for an unknown key or a wrong secret.
	validate_api_key_secret(api_key, api_secret)
	if frappe.session.user not in endpoint_users():
		# A key of any other user stays a normal Frappe key. It is not a bearer value here.
		raise frappe.AuthenticationError
	frappe.local.flags[FLAG] = True


def bearer_key_used():
	"""Return True when this request was named by the bearer key hook."""
	return bool(getattr(frappe.local, "flags", {}).get(FLAG))
