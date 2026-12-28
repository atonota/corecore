# SPDX-License-Identifier: MIT
"""Addresses of the configured identity provider (decisions 0028 and 0046).

idpass is the default provider. Its addresses are derived from the `keycloak_*` settings, without a
network call. When the site setting `identity_oidc_issuer` names another standard OpenID Connect
provider, the addresses come from OpenID Connect Discovery of exactly that issuer:

- every address is HTTPS and the document must repeat the configured issuer,
- the server itself only calls the issuer's host or a host in `identity_oidc_extra_hosts`,
- a document that breaks a rule gives no address, so no session opens.
"""

import json
import threading
import time
from urllib.parse import urlencode, urlsplit

import frappe
from frappe import _

from platform_core.identity import helpers
from platform_core.identity.exceptions import IdentityProviderUnavailable

DISCOVERY_PATH = "/.well-known/openid-configuration"
TTL_SECONDS = 600
TIMEOUT = 5
MAX_BYTES = 256 * 1024
_CACHE: dict = {}
_LOCK = threading.Lock()


def forget_cached() -> None:
	with _LOCK:
		_CACHE.clear()


def _unavailable(reason: str) -> IdentityProviderUnavailable:
	# The reason is a fixed word. The provider's answer is never logged.
	frappe.logger("platform_core.identity", allow_site=True).warning("OIDC discovery refused: %s", reason)
	return IdentityProviderUnavailable(
		_("The identity provider could not be reached.", context="platform_core.identity")
	)


def is_https_url(url: object) -> bool:
	"""An absolute HTTPS address without credentials, fragment, spaces or control characters."""
	if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
		return False
	try:
		address = urlsplit(url)
		port = address.port
	except ValueError:
		return False
	return (
		address.scheme == "https"
		and bool(address.hostname)
		and port != 0
		and address.username is None
		and not address.fragment
	)


def _document(settings) -> dict:
	key = (settings.issuer, settings.extra_hosts)
	with _LOCK:
		cached = _CACHE.get(key)
	if cached and time.monotonic() < cached[0]:
		return cached[1]
	document = _checked(_fetch(settings.issuer), settings)
	with _LOCK:
		_CACHE[key] = (time.monotonic() + TTL_SECONDS, document)
	return document


def _fetch(issuer: str) -> object:
	import requests

	if not is_https_url(issuer):
		raise _unavailable("issuer_not_https")
	try:
		with requests.get(
			issuer.rstrip("/") + DISCOVERY_PATH,
			headers={"Accept": "application/json"},
			timeout=TIMEOUT,
			allow_redirects=False,
			stream=True,
		) as response:
			status, body = response.status_code, b""
			for chunk in response.iter_content(16 * 1024):
				body += chunk
				if len(body) > MAX_BYTES:
					raise _unavailable("unexpected_answer")
	except requests.RequestException as error:
		raise _unavailable("request_failed") from error
	if status != 200:
		raise _unavailable("unexpected_answer")
	try:
		return json.loads(body)
	except ValueError as error:
		raise _unavailable("invalid_json") from error


def _checked(document: object, settings) -> dict:
	if not isinstance(document, dict) or document.get("issuer") != settings.issuer:
		raise _unavailable("issuer_mismatch")
	hosts = {urlsplit(settings.issuer).hostname, *settings.extra_hosts}
	for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
		if not is_https_url(document.get(name)):
			raise _unavailable("invalid_address")
	for name in ("token_endpoint", "jwks_uri"):
		if urlsplit(document[name]).hostname not in hosts:
			raise _unavailable("host_not_allowed")
	end_session = document.get("end_session_endpoint")
	return {
		"authorization": document["authorization_endpoint"],
		"token": document["token_endpoint"],
		"jwks": document["jwks_uri"],
		"end_session": end_session if is_https_url(end_session) else None,
	}


def _with_query(url: str, params: dict) -> str:
	return url + ("&" if "?" in url else "?") + urlencode(params)


def jwks_url(settings) -> str:
	if settings.other_provider:
		return _document(settings)["jwks"]
	return helpers.jwks_url(settings.internal_url, settings.realm)


def token_url(settings) -> str:
	if settings.other_provider:
		return _document(settings)["token"]
	return helpers.token_url(settings.internal_url, settings.realm)


def authorization_endpoint(settings) -> str:
	return _document(settings)["authorization"]


def authorize_url(
	settings,
	redirect_uri: str,
	state: str,
	nonce: str,
	challenge: str,
	extra_scopes: tuple[str, ...] = (),
	**options,
) -> str:
	if not settings.other_provider:
		return helpers.authorize_url(
			settings.public_url,
			settings.realm,
			settings.client_id,
			redirect_uri,
			state,
			nonce,
			challenge,
			scope=" ".join(("openid", *extra_scopes)),
			**options,
		)
	return _with_query(
		authorization_endpoint(settings),
		helpers.authorize_params(
			settings.client_id,
			redirect_uri,
			state,
			nonce,
			challenge,
			scope="openid email profile",
			**options,
		),
	)


def end_session_url(settings, return_to: str) -> str:
	"""The provider's sign-out address. A provider without one only gets the site's own sign-out."""
	if not settings.other_provider:
		return helpers.end_session_url(settings.public_url, settings.realm, settings.client_id, return_to)
	try:
		address = _document(settings)["end_session"]
	except IdentityProviderUnavailable:
		return return_to
	if not address:
		return return_to
	return _with_query(address, {"client_id": settings.client_id, "post_logout_redirect_uri": return_to})
