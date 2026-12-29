"""Sign-in and sign-out endpoints. The identity module implements the sign-in policy."""

from collections.abc import Callable
from functools import wraps

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.identity import (
	csrf_token,
	helpers,
	impersonation,
	login_accounts,
	provider_setup,
	sign_in,
	sign_out,
	support_session,
)
from platform_core.identity.exceptions import (
	IdentityLinkMissing,
	IdentityServiceUnavailable,
	InvalidInput,
	InvalidRedirect,
	KeycloakLoginNotConfigured,
	LoginReadForbidden,
)
from platform_core.identity.safe_errors import safe_errors
from platform_core.shell.http import no_store, require_session


def _render_browser_rate_limit(function: Callable[..., None]) -> Callable[..., None]:
	@wraps(function)
	def wrapped(*args: object, **kwargs: object) -> None:
		try:
			return function(*args, **kwargs)
		except frappe.RateLimitExceededError:
			if frappe.form_dict.get("cmd") and not frappe.request.path.startswith("/api/"):
				# Legacy cmd dispatch builds its own JSON response and ignores the return value.
				frappe.local.response.update(http_status_code=429, exc_type="RateLimitExceededError")
				return
			accept = frappe.get_request_header("Accept") or ""
			if not accept.startswith("text") or "application/json" in accept or frappe.local.is_ajax:
				raise
			# Frappe's site-wide limiter cannot render an endpoint-level 429.
			frappe.respond_as_web_page(
				_("Sign-in failed", context="platform_core.identity"),
				_(
					"You hit the rate limit because of too many requests. Please try after sometime.",
					context="platform_core.identity",
				),
				http_status_code=429,
				indicator_color="red",
			)

	return wrapped


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=20, seconds=60)
def get_login_url(redirect_to: str | None = None) -> dict:
	"""Builds the Keycloak sign-in address. `state` is generated on the server. `redirect_to` must be a relative path."""
	return sign_in.build_login_url(redirect_to)


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@_render_browser_rate_limit
@rate_limit(limit=20, seconds=60)
def start_login(
	redirect_to: str | None = None,
	switch_account: int = 0,
	provider: str | None = None,
	prompt: str | None = None,
	max_age: int | None = None,
	acr_values: str | None = None,
) -> None:
	"""Browser entry point of the sign-in: same work as `get_login_url`, then a 302 to Keycloak.
	The brand button on the tenant `/login` page links here.

	`provider` names an open sign-in platform of this site (G-159, AJA-473). Keycloak then gets
	`kc_idp_hint` and the browser goes straight to that platform. Any other value is refused.
	The re-authentication address of a sensitive operation (G-163) adds `prompt=login`, `max_age=0`
	and `acr_values`; only those values are accepted."""
	try:
		if (
			prompt not in (None, "", "login")
			or max_age not in (None, 0)
			or acr_values
			not in (
				None,
				"",
				*helpers.ACR_LEVELS,
			)
		):
			frappe.throw(
				_("The sign-in options are not valid.", context="platform_core.identity"), InvalidInput
			)
		alias = login_accounts.require_open_provider(provider) if provider is not None else None
		result = sign_in.build_login_url(
			redirect_to,
			force_login=switch_account == 1 or prompt == "login",
			acr_values=acr_values or None,
			max_age=max_age,
			provider=alias,
		)
	except _BROWSER_REFUSALS as error:
		_refuse_in_browser(error)
		return
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = result["login_url"]


# The link route takes no record selector. The person comes only from the session and its identity link.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@_render_browser_rate_limit
@rate_limit(limit=20, seconds=60, user_based=True)
@safe_errors
def start_link(provider: str | None = None, redirect_to: str | None = None) -> None:
	"""Starts Keycloak's account link for one open platform, then a 302 to Keycloak (G-160, AJA-473).

	The account page links here. Keycloak gets `kc_action=idp_link:<provider>`. Keycloak links by the
	platform's own user id, never by e-mail. The callback accepts only the subject of this session.
	Guests get 403 from Frappe. A `subject` or `user` parameter is refused."""
	require_session()
	try:
		login_accounts.reject_parameters("provider", "redirect_to")
		alias = login_accounts.checked_alias(provider)
		subject = login_accounts.session_subject()
		login_accounts.require_open_provider(alias)
		attempt = sign_in.build_login_url(redirect_to, provider=alias, link_subject=subject)
	except _BROWSER_REFUSALS as error:
		_refuse_in_browser(error)
		return
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = attempt["login_url"]


_BROWSER_REFUSALS = (
	InvalidInput,
	InvalidRedirect,
	KeycloakLoginNotConfigured,
	IdentityLinkMissing,
	LoginReadForbidden,
	IdentityServiceUnavailable,
)


def _refuse_in_browser(error: Exception) -> None:
	"""The two start routes are page changes. A refusal is an HTML page with the error's own status."""
	frappe.local.response_headers["Cache-Control"] = "no-store"
	frappe.respond_as_web_page(
		_("Sign-in failed", context="platform_core.identity"),
		str(error),
		http_status_code=error.http_status_code,
		indicator_color="red",
	)


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@_render_browser_rate_limit
@rate_limit(limit=20, seconds=60)
@safe_errors
def keycloak_callback(
	code: str | None = None,
	state: str | None = None,
	error: str | None = None,
	error_description: str | None = None,
) -> None:
	"""Keycloak redirect target. Consumes the state once, checks the browser cookie, exchanges the code with
	PKCE, verifies the ID token and opens the Frappe session. Answers with a redirect or an HTML error page."""
	try:
		target = sign_in.complete_callback(code, state, error)
	except sign_in.SignInRefusedError as refusal:
		# Releases the identity lock at once (merge review E1). Nothing of a refused sign-in is kept.
		frappe.db.rollback()
		if isinstance(refusal, sign_in.TenantAccountMissingError):
			frappe.local.response_headers["Cache-Control"] = "no-store"
			frappe.respond_as_web_page(
				refusal.message,
				refusal.message,
				http_status_code=403,
				template="tenant_account_missing",
				context={"switch_account_url": sign_in.switch_account_url()},
			)
			return
		frappe.respond_as_web_page(
			_("Sign-in failed", context="platform_core.identity"),
			refusal.message,
			http_status_code=refusal.status,
			indicator_color="red",
		)
		return
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = target


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=20, seconds=60, user_based=True)
def logout() -> dict:
	"""Closes the Frappe session and returns the Keycloak logout address."""
	return sign_out.logout_current_session()


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=30, seconds=60, user_based=True)
def get_csrf_token() -> dict:
	"""Returns the CSRF token of the current session. The separate frontend is served as static files, so it
	reads the token here instead of from the page. A session without a token gets one; only one request per
	session creates it (`identity/csrf_token.py`). An expired session gets 401 `SessionExpired` from Frappe.
	`require_session` sets `Cache-Control: private, no-store`; there is no `ETag` and no conditional reply."""
	require_session()
	return {"csrf_token": csrf_token.session_csrf_token()}


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=10, seconds=60, user_based=True)
def setup_keycloak_login() -> dict:
	"""Creates or updates the Keycloak “Social Login Key” from site settings. System Manager only."""
	frappe.only_for("System Manager")
	return provider_setup.ensure_social_login_key()


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
# The sign-in screen calls this before sign-in, so guests may call it (AJA-516, panel contract G-159).
# A guest limit counts per IP address. A per-user limit would put every guest into one bucket.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=login_accounts.RATE_LIMIT, seconds=60)
@safe_errors
def list_login_providers() -> dict:
	"""The sign-in platforms this site may show (G-159, AJA-459, AJA-516). The list comes from identity-sync.

	No session is needed. The reply names no person: each row has only `alias` and `display_name`.
	The method takes no parameters and only GET. The reply is never stored (`no-store`)."""
	no_store()
	login_accounts.reject_parameters()
	return login_accounts.list_login_providers()


# The login routes validate browser state and never take a Frappe record selector. Session routes check the current session or role.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=login_accounts.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def list_linked_accounts() -> dict:
	"""The linked platforms of the signed-in user (G-160, AJA-459). The list comes from identity-sync.

	The person comes only from the session and its identity link. A `subject` or `user` parameter
	is refused. Guests get 403. The reply is never stored (`no-store`)."""
	require_session()
	login_accounts.reject_parameters()
	return login_accounts.list_linked_accounts()


# The ticket is single-use, bound to this site and checked by Press (O-65). Press stays authoritative.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=20, seconds=60)
def start_support_session(ticket: str) -> dict:
	"""Opens a customer-approved support session. Every later request is rechecked with Press."""
	return support_session.start(ticket)


def _reject_extra_impersonation_fields(*allowed_fields: str) -> None:
	allowed = set(allowed_fields) | {"cmd"}
	for field_name in frappe.form_dict:
		if field_name not in allowed:
			frappe.throw(
				_("The support session is not authorized.", context="platform_core.identity"),
				frappe.PermissionError,
			)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60, user_based=True)
def impersonate(user: str, reason: str) -> dict:
	"""Opens a consent-bound impersonation session from an active scoped support session (CC-P231)."""
	require_session()
	if not frappe.has_permission("User", "impersonate", ignore_share_permissions=True):
		frappe.throw(
			_("The support session is not authorized.", context="platform_core.identity"),
			frappe.PermissionError,
		)
	_reject_extra_impersonation_fields("user", "reason")
	return impersonation.default_impersonation_service().impersonate(user=user, reason=reason)


# The consenting person comes strictly from the session; any `user` parameter is refused with 403.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=20, seconds=60, user_based=True)
def grant_impersonation_consent(
	support_session: str,
	expires_in: int = impersonation.DEFAULT_CONSENT_SECONDS,
) -> dict:
	"""Grants explicit target-user consent for one active `PLT Support Session` on this site (CC-P231)."""
	require_session()
	_reject_extra_impersonation_fields("support_session", "expires_in")
	return impersonation.default_impersonation_service().grant_consent(
		support_session=support_session,
		expires_in=expires_in,
	)


# The revoking person comes strictly from the session; any `user` parameter is refused with 403.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=20, seconds=60, user_based=True)
def revoke_impersonation_consent(support_session: str | None = None) -> dict:
	"""Revokes the signed-in user's impersonation consent and ends active impersonation sessions (CC-P231)."""
	require_session()
	_reject_extra_impersonation_fields("support_session")
	return impersonation.default_impersonation_service().revoke_consent(
		support_session=support_session,
	)


# The link route takes no record selector. The person comes only from the session and its identity link.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=10, seconds=60, user_based=True)
@safe_errors
def unlink_account(provider: str | None = None) -> dict:
	"""Removes the signed-in user's link to one platform (G-160, AJA-473). The reply is the new list.

	The body is `{"provider": "<alias>"}`. The reply has the `list_linked_accounts` shape.
	The last way to sign in gives 409 `LastSignInMethod`. Guests get 403. A `subject` or `user`
	parameter is refused. Frappe checks the CSRF token. The reply is never stored (`no-store`)."""
	require_session()
	login_accounts.reject_parameters("provider")
	return login_accounts.unlink_account(provider)
