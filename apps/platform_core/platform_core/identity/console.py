# SPDX-License-Identifier: MIT
"""The “Identity” section of the panel reads and writes the identity service (decision 0046).

- The browser calls this site only, with its cookie session and CSRF token. It gets no token of the service.
- This server calls the service with the signed-in person's own short-lived access token. The site has no
  right of its own there, so the service decides on every call which organization the person may see.
- `OPERATIONS` is a fixed list. The request cannot name a path, a host or a person.
- The replies are built again from an allow list. The service's own error text is not shown.
- Site setting `identity_console_url`: HTTPS address of the service. Empty means the section is closed.
"""

import base64
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import frappe
from frappe import _

from platform_core.identity import keycloak_session, login_accounts, site_settings
from platform_core.identity.exceptions import (
	IdentityConsoleConflict,
	IdentityConsoleForbidden,
	IdentityConsoleNoAccount,
	IdentityConsoleNotConfigured,
	IdentityConsoleSignInAgain,
	IdentityServiceUnavailable,
	InvalidInput,
)
from platform_core.identity.user_admin import require_manager
from platform_core.shell.request_header import outbound_headers

URL_KEY = "identity_console_url"
AUDIENCE = "identity-console"
# Optional client scope of the site's sign-in client. It adds only the audience above.
SCOPE = "aud-identity-console"
RATE_LIMIT = 60
# operation: (HTTP method, path in the service, parameters)
OPERATIONS = {
	"list_organizations": ("GET", "console.organizations", ()),
	"create_organization": ("POST", "organizations.create_organization", ("organization_name",)),
	"list_applications": ("GET", "console.applications", ("organization",)),
	"get_application": ("GET", "applications.application", ("client_id",)),
	"register_application": (
		"POST",
		"applications.register",
		("organization", "application_name", "environment"),
	),
	"add_return_address": ("POST", "callbacks.add", ("client_id", "redirect_uri")),
	"list_invitations": ("GET", "team.invitations", ("client_id",)),
	"invite_member": ("POST", "team.invite", ("client_id", "email")),
	"get_usage": ("GET", "usage.summary", ("organization",)),
}
_CLIENT_ID = re.compile(r"idpass-[0-9a-f]{32}")
_PAGE_PATH = re.compile(r"(?:/[a-z0-9-]+)+")
_MAX_VALUE_LENGTH = 2048
_MAX_ROWS = 1000
_TIMEOUT_SECONDS = 5
_MAX_RESPONSE_BYTES = 512 * 1024
# Named tuples keep the file readable for the security scan, which still runs on Python 3.12.
_INVALID_JSON = (ValueError, RecursionError)
_INVALID_REPLY = (KeyError, TypeError, ValueError)
_TRANSPORT_ERRORS = (HTTPException, OSError, ValueError, RecursionError)


class _NoRedirect(HTTPRedirectHandler):
	def redirect_request(self, req, fp, code, msg, headers, newurl):
		# The request carries the person's token for the configured host only.
		return None


_OPENER = build_opener(_NoRedirect())


def service_url() -> str | None:
	"""The checked root address of the service, or None. A broken value closes the section."""
	root_url = frappe.conf.get(URL_KEY)
	if not isinstance(root_url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in root_url):
		return None
	try:
		address = urlsplit(root_url)
		_port = address.port
	except ValueError:
		return None
	if (
		address.scheme != "https"
		or not address.hostname
		or address.username is not None
		or address.query
		or address.fragment
		or address.path not in ("", "/")
	):
		return None
	return root_url.rstrip("/")


def sign_in_scopes() -> tuple[str, ...]:
	"""Extra sign-in scope. Only a site with the section asks for it: the realm must know the scope first."""
	return (SCOPE,) if service_url() and not site_settings.other_issuer() else ()


def _unavailable(operation: str, reason: str) -> IdentityServiceUnavailable:
	# The log names the operation and the reason. It never names the person, a value or the token.
	frappe.logger("identity_console").warning(
		"identity service call failed: operation=%s outcome=%s", operation, reason
	)
	return IdentityServiceUnavailable(
		_("The identity service is not available. Try again later.", context="platform_core.identity")
	)


def _sign_in_again() -> IdentityConsoleSignInAgain:
	return IdentityConsoleSignInAgain(
		_("Sign in again to open the identity section.", context="platform_core.identity")
	)


def _has_audience(token: str) -> bool:
	"""Read the audience without a signature check: the token came straight from the identity provider.

	The service verifies the token itself. This only gives a clear answer to a session that is too old.
	"""
	try:
		part = token.split(".")[1]
		claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
		return claims.get("aud") in (AUDIENCE, [AUDIENCE])
	except (AttributeError, IndexError, ValueError):
		return False


def _send(method: str, url: str, values: dict, token: str) -> tuple[int, object]:
	headers = {"Accept": "application/json", "Authorization": f"Bearer {token}", **outbound_headers()}
	request_body = None
	if method == "GET":
		url = f"{url}?{urlencode(values)}" if values else url
	else:
		request_body = json.dumps(values).encode("utf-8")
		headers["Content-Type"] = "application/json"
	request = Request(url, data=request_body, headers=headers, method=method)
	try:
		with _OPENER.open(request, timeout=_TIMEOUT_SECONDS) as response:
			status, body = response.status, response.read(_MAX_RESPONSE_BYTES + 1)
	except HTTPError as error:
		with error:
			status, body = error.code, error.read(_MAX_RESPONSE_BYTES + 1)
		try:
			return status, json.loads(body)
		except _INVALID_JSON:
			return status, None
	if len(body) > _MAX_RESPONSE_BYTES:
		raise ValueError("response is too large")
	return status, json.loads(body)


def _refusal(operation: str, status: int, body: object) -> Exception:
	if status == 401:
		keycloak_session.forget_access_token(frappe.session.sid)
		return _sign_in_again()
	if status == 403:
		if isinstance(body, dict) and body.get("idpass_error") == "account_missing":
			return IdentityConsoleNoAccount(
				_("You have no account in the identity service yet.", context="platform_core.identity")
			)
		return IdentityConsoleForbidden(
			_("You cannot see or change this record.", context="platform_core.identity")
		)
	if status == 409:
		return IdentityConsoleConflict(_("This record already exists.", context="platform_core.identity"))
	if status in (400, 417):
		return InvalidInput(
			_("The identity service did not accept this value.", context="platform_core.identity")
		)
	return _unavailable(operation, f"status_{status}")


def _checked_values(names: tuple[str, ...], values: dict) -> dict:
	for name in names:
		parameter = values.get(name)
		if (
			not isinstance(parameter, str)
			or not parameter.strip()
			or len(parameter) > _MAX_VALUE_LENGTH
			or (name == "client_id" and not _CLIENT_ID.fullmatch(parameter))
		):
			frappe.throw(_("Fill in every field.", context="platform_core.identity"), InvalidInput)
	return {name: values[name] for name in names}


def call(operation: str, **values: object) -> dict:
	"""Run one listed operation for the signed-in administrator and return the checked reply."""
	method, path, names = OPERATIONS[operation]
	require_manager()
	login_accounts.reject_parameters(*names)
	root = service_url()
	if root is None or site_settings.other_issuer():
		raise IdentityConsoleNotConfigured(
			_("The identity section is not set up on this site.", context="platform_core.identity")
		)
	checked = _checked_values(names, values)
	# The session must be the person's own. A support or impersonation session has no such link.
	session_state = frappe.session.data or {}
	if session_state.get("impersonated_by"):
		raise IdentityConsoleForbidden(
			_("You cannot see or change this record.", context="platform_core.identity")
		)
	login_accounts.session_subject()
	try:
		token = keycloak_session.access_token(frappe.session.sid, session_state)
	except keycloak_session.AccessTokenError:
		raise _sign_in_again() from None
	except keycloak_session.KeycloakUnreachableError:
		raise _unavailable(operation, "token_failed") from None
	if not _has_audience(token):
		raise _sign_in_again()
	try:
		status, body = _send(method, f"{root}/api/method/idpass_cloud.{path}", checked, token)
	except _TRANSPORT_ERRORS:
		raise _unavailable(operation, "no_answer") from None
	if status != 200:
		refusal = _refusal(operation, status, body)
		if operation == "list_organizations" and isinstance(refusal, IdentityConsoleNoAccount):
			return {
				"account_ready": False,
				"service_url": root,
				"invitation_url": None,
				"organizations": [],
			}
		raise refusal
	try:
		return _REPLIES[operation](body["message"], checked)
	except _INVALID_REPLY:
		raise _unavailable(operation, "invalid_reply") from None


def _text(row: dict, name: str) -> str:
	text = row[name]
	if not isinstance(text, str) or not text or len(text) > _MAX_VALUE_LENGTH:
		raise ValueError(name)
	return text


def _count(row: dict, name: str) -> int:
	count = row[name]
	if type(count) is not int or count < 0:
		raise ValueError(name)
	return count


def _choice(row: dict, name: str, allowed: tuple[str, ...]) -> str:
	choice = row[name]
	if choice not in allowed:
		raise ValueError(name)
	return choice


def _rows(rows: object) -> list:
	if not isinstance(rows, list) or len(rows) > _MAX_ROWS:
		raise ValueError("rows")
	return rows


def _same(row: dict, name: str, asked: dict) -> str:
	"""The reply must be about the record that was asked for."""
	if row[name] != asked[name]:
		raise ValueError(name)
	return asked[name]


def _application(row: dict) -> dict:
	return {
		"client_id": _text(row, "client_id"),
		"application_name": _text(row, "application_name"),
		"environment": _choice(row, "environment", ("test", "live")),
	}


def _invitation_url(reply: dict) -> str | None:
	"""The page where an invited person accepts: the address from the site setting and the service's path.

	An older service sends no path. The panel then shows no address instead of a broken one.
	"""
	path = reply.get("invitation_path")
	if not isinstance(path, str) or len(path) > _MAX_VALUE_LENGTH or not _PAGE_PATH.fullmatch(path):
		return None
	return f"{service_url()}{path}"


def _organizations(reply: dict, asked: dict) -> dict:
	return {
		"account_ready": True,
		"service_url": service_url(),
		"invitation_url": _invitation_url(reply),
		"organizations": [
			{
				"organization": _text(row, "organization"),
				"organization_name": _text(row, "organization_name"),
				"can_manage": row["can_manage"] is True,
			}
			for row in _rows(reply["organizations"])
		],
	}


def _created_organization(reply: dict, asked: dict) -> dict:
	return {
		"organization": _text(reply, "name"),
		"organization_name": _text(reply, "organization_name"),
	}


def _applications(reply: dict, asked: dict) -> dict:
	(group,) = _rows(reply["organizations"])
	return {
		"organization": _same(group, "organization", asked),
		"applications": [_application(row) for row in _rows(group["applications"])],
	}


def _one_application(reply: dict, asked: dict) -> dict:
	_same(reply, "client_id", asked)
	addresses = _rows(reply["redirect_uris"])
	if not all(isinstance(address, str) for address in addresses):
		raise ValueError("redirect_uris")
	return {
		"organization": _text(reply, "organization"),
		**_application(reply),
		"redirect_uris": list(addresses),
	}


def _registered(reply: dict, asked: dict) -> dict:
	return {"organization": _same(reply, "organization", asked), **_application(reply)}


def _address_added(reply: dict, asked: dict) -> dict:
	return {"client_id": _same(reply, "client_id", asked), "redirect_uri": _text(reply, "redirect_uri")}


def _invitations(reply: dict, asked: dict) -> dict:
	return {
		"client_id": _same(reply, "client_id", asked),
		"invitations": [
			{"email": _text(row, "email"), "status": _choice(row, "status", ("Invited", "Accepted"))}
			for row in _rows(reply["invitations"])
		],
	}


def _invited(reply: dict, asked: dict) -> dict:
	return {
		"client_id": _same(reply, "client_id", asked),
		"email": _text(reply, "email"),
		"status": _choice(reply, "status", ("Invited", "Accepted")),
	}


def _usage(reply: dict, asked: dict) -> dict:
	month = _text(reply, "month")
	if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
		raise ValueError("month")
	return {
		"organization": _same(reply, "organization", asked),
		"month": month,
		**{name: _count(reply, name) for name in ("active_users", "free_limit", "free_remaining")},
	}


_REPLIES = {
	"list_organizations": _organizations,
	"create_organization": _created_organization,
	"list_applications": _applications,
	"get_application": _one_application,
	"register_application": _registered,
	"add_return_address": _address_added,
	"list_invitations": _invitations,
	"invite_member": _invited,
	"get_usage": _usage,
}
