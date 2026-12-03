"""Trim guest API error bodies to a generic message and a public error type (AJA-5431).

The framework's error body can carry the traceback line, the internal exception
class name and message keys that contain the framework name. A visitor without a
session gets only a generic text for the HTTP status; the status code is kept.
The text is in "error" (v1) or in "errors[].message" (v2).

The API contracts let clients recognise an error by `exc_type` (v1) or `type`
(v2), and the identity sync service relies on it. So a type stays only when it
is in PUBLIC_ERROR_TYPES. Every other type is dropped. A type that names a
vendor product is not in the list either; the client then uses the status code.
A standard OAuth error code in "error" stays too, because OAuth clients read it.
Signed-in users keep the full body, so their error flow does not change.
"""

import json

from frappe import _
from werkzeug.wrappers import Response

GUEST_USERS = frozenset({"", "Guest"})

# Generic error types that the API contracts name for any endpoint.
GENERIC_ERROR_TYPES = frozenset(
	{
		"AuthenticationError",
		"CSRFTokenError",
		"DataError",
		"DoesNotExistError",
		"PermissionError",
		"RateLimitExceededError",
		"SessionExpired",
		"TimestampMismatchError",
		"ValidationError",
	}
)
# Error classes that Platform Core defines for its own endpoints.
PLATFORM_ERROR_TYPES = frozenset(
	{
		"ActionRefused",
		"BillingIdentityError",
		"BillingNotConnected",
		"CallBudgetUnavailable",
		"DeleteFailed",
		"DeletionKeyMissing",
		"DeskRoleNotAllowed",
		"EmailInUse",
		"EmailMismatch",
		"EmailNotVerified",
		"IdempotencyInProgressError",
		"IdempotencyKeyMissingError",
		"IdempotencyKeyReusedError",
		"IdentityConflict",
		"IdentityDeleted",
		"IdentityInternalError",
		"IdentityLinkMissing",
		"IdentityNotFound",
		"IdentityServiceUnavailable",
		"InvalidInput",
		"InvalidLogoutToken",
		"InvalidRedirect",
		"InvalidSummaryQuery",
		"InvitationChanged",
		"LastSignInMethod",
		"LoginReadForbidden",
		"MarketNotOpenError",
		"MarketRequiredError",
		"NoticeSignatureRejected",
		"PayloadTooLarge",
		"PendingWrites",
		"PreviewRequired",
		"ReauthenticationRequired",
		"SelectionChanged",
		"ServiceTokenRejected",
		"TermsAcceptanceRefused",
		"TransactionActive",
		"UnknownIssuer",
		"VerificationNotConfigured",
		"VersionConflictError",
		"WrongState",
	}
)
PUBLIC_ERROR_TYPES = GENERIC_ERROR_TYPES | PLATFORM_ERROR_TYPES
# Standard OAuth 2.0 and OpenID Connect error codes. OAuth clients read the code
# in "error" (RFC 6749 5.2 and 4.1.2.1, RFC 6750 3.1, RFC 7009 2.2.1, RFC 8628
# 3.5, OpenID Connect Core 3.1.2.6). Any other text in "error" is replaced.
OAUTH_ERROR_CODES = frozenset(
	{
		"access_denied",
		"account_selection_required",
		"authorization_pending",
		"consent_required",
		"expired_token",
		"insufficient_scope",
		"interaction_required",
		"invalid_client",
		"invalid_grant",
		"invalid_request",
		"invalid_request_object",
		"invalid_request_uri",
		"invalid_scope",
		"invalid_token",
		"login_required",
		"registration_not_supported",
		"request_not_supported",
		"request_uri_not_supported",
		"server_error",
		"slow_down",
		"temporarily_unavailable",
		"unauthorized_client",
		"unsupported_grant_type",
		"unsupported_response_type",
		"unsupported_token_type",
	}
)
# Body keys of the framework that carry the traceback or internal names. In v1,
# "message" is the return value of a call, so an error body does not keep it.
INTERNAL_KEYS = frozenset({"exception", "exc", "exc_type", "message"})


def generic_message(status: int) -> str:
	"""Return the generic, translated text for an HTTP error status."""
	if status == 401:
		return _("Sign in to continue.", context="platform_core.shell")
	if status == 403:
		return _("You are not allowed to do this.", context="platform_core.shell")
	if status == 404:
		return _("The requested item was not found.", context="platform_core.shell")
	if status == 429:
		return _("Too many requests. Try again later.", context="platform_core.shell")
	if status >= 500:
		return _("The server could not complete the request.", context="platform_core.shell")
	return _("The request could not be completed.", context="platform_core.shell")


def public_type(candidate: object) -> str | None:
	return candidate if isinstance(candidate, str) and candidate in PUBLIC_ERROR_TYPES else None


def trimmed_v1_body(body: dict, message: str) -> dict:
	# Keys that start with "_" are framework message and debug keys.
	kept = {key: field for key, field in body.items() if key not in INTERNAL_KEYS and not key.startswith("_")}
	if error_type := public_type(body.get("exc_type")):
		kept["exc_type"] = error_type
	# "error" may hold a list or an object, so check the type before the lookup.
	error_code = body.get("error")
	if not (isinstance(error_code, str) and error_code in OAUTH_ERROR_CODES):
		kept["error"] = message
	return kept


def trimmed_v2_body(body: dict, message: str) -> dict:
	errors = body.get("errors")
	types = (
		[error.get("type") for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []
	)
	trimmed = []
	for error_type in types or [None]:
		error = {"message": message}
		if public := public_type(error_type):
			error = {"type": public, **error}
		trimmed.append(error)
	return {"errors": trimmed}


def hide_guest_error_details(response: Response | None, user: str | None, path: str) -> None:
	if response is None or response.status_code < 400 or (user or "") not in GUEST_USERS:
		return
	if response.mimetype != "application/json" or response.is_streamed:
		return
	message = generic_message(response.status_code)
	try:
		body = json.loads(response.get_data())
	except (ValueError, UnicodeDecodeError, RecursionError):
		body = None
	if not isinstance(body, dict):
		body = {}
	trimmed = (
		trimmed_v2_body(body, message) if path.startswith("/api/v2/") else trimmed_v1_body(body, message)
	)
	response.set_data(json.dumps(trimmed))
