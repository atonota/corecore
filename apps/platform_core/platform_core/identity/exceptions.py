"""Error classes of the identity endpoints. `http_status_code` sets the HTTP status (frappe/app.py:363).

Clients read the `exc_type` field of the response. The class names are listed in the OpenAPI contract.
"""

import frappe


class InvalidRedirect(frappe.ValidationError):
	http_status_code = 400


class KeycloakSettingsMissing(frappe.ValidationError):
	http_status_code = 400


class InvalidInput(frappe.ValidationError):
	http_status_code = 400


class PayloadTooLarge(frappe.ValidationError):
	http_status_code = 413


class KeycloakLoginNotConfigured(frappe.ValidationError):
	http_status_code = 503


class IdentityProviderUnavailable(KeycloakLoginNotConfigured):
	"""Another OIDC provider did not publish usable addresses. No session opens (decision 0046)."""

	skip_error_log = True


class KeycloakKeysUnavailable(frappe.ValidationError):
	"""Expected outage of the identity provider. Frappe snapshots 5xx errors together with the request
	body (frappe/app.py:428); `skip_error_log` keeps personal data of identity requests out of Error Log.
	The module writes its own data-free log entry instead."""

	http_status_code = 503
	skip_error_log = True


class InvalidLogoutToken(frappe.ValidationError):
	http_status_code = 400


class ServiceTokenRejected(frappe.AuthenticationError):
	http_status_code = 401


class UnknownIssuer(frappe.ValidationError):
	http_status_code = 400


class DeskRoleNotAllowed(frappe.ValidationError):
	http_status_code = 400


class EmailMismatch(frappe.ValidationError):
	http_status_code = 409


class EmailChangeNotAllowed(frappe.ValidationError):
	"""The own-profile endpoint never changes the e-mail. Keycloak owns it (CC-P245)."""

	http_status_code = 400


class EmailNotVerified(frappe.ValidationError):
	http_status_code = 409


class IdentityConflict(frappe.ValidationError):
	http_status_code = 409


class EmailInUse(frappe.ValidationError):
	http_status_code = 409


class IdentityNotFound(frappe.DoesNotExistError):
	http_status_code = 404


class IdentityDeleted(frappe.ValidationError):
	"""The identity `(iss, sub)` was deleted (O-27). It cannot be provisioned, enabled or renamed again."""

	http_status_code = 410


class AnonymizationPending(frappe.ValidationError):
	"""The personal data is gone, but a job still replaces the old address in the owner fields. Try again."""

	http_status_code = 409


class DeletionKeyMissing(frappe.ValidationError):
	"""The site setting `kimlik_deletion_hmac_key` is missing. Identity changes fail closed."""

	http_status_code = 503


class IdentityInternalError(frappe.ValidationError):
	"""An unexpected server error of an identity endpoint. The message carries no request data (review E2)."""

	http_status_code = 500
	skip_error_log = True


class IdentityLinkMissing(frappe.PermissionError):
	"""The session has no Keycloak subject that matches the identity link of the signed-in user (AJA-459).

	The site then sends no request to identity-sync. The message names no person."""

	http_status_code = 403


class LoginReadForbidden(frappe.PermissionError):
	"""identity-sync refused the read. The person is unknown or belongs to another tenant (AJA-459).

	Both cases give the same answer, so the reply does not tell whether a person exists."""

	http_status_code = 403


class IdentityServiceUnavailable(frappe.ValidationError):
	"""identity-sync or Keycloak did not answer, or the answer was not usable (AJA-459).

	The message carries no secret, no token and no internal address. An outage is expected:
	`safe_errors` writes no Error Log row for it, so an outage cannot flood the Error Log."""

	http_status_code = 503
	skip_error_log = True
	expected_outage = True


class LastSignInMethod(frappe.ValidationError):
	"""The link is the user's last way to sign in. identity-sync kept it (AJA-473)."""

	http_status_code = 409


class CompanyAddressTaken(frappe.ValidationError):
	"""CC-69: another application already holds this company address."""

	http_status_code = 409


class CompanyClosed(frappe.ValidationError):
	"""The company of this site is closed permanently (CC-75). Only a suspended company opens again."""

	http_status_code = 409


class IdentityConsoleNotConfigured(frappe.ValidationError):
	"""This site has no address of the identity service, or signs in with another provider (decision 0046)."""

	http_status_code = 503
	skip_error_log = True
	expected_outage = True


class IdentityConsoleSignInAgain(frappe.ValidationError):
	"""The session has no token for the identity service. A new sign-in brings one."""

	http_status_code = 409


class IdentityConsoleNoAccount(frappe.ValidationError):
	"""The person has no account in the identity service yet."""

	http_status_code = 409


class IdentityConsoleForbidden(frappe.PermissionError):
	"""The identity service refused the organization or the application. Foreign and missing look the same."""

	http_status_code = 403


class IdentityConsoleConflict(frappe.ValidationError):
	http_status_code = 409


class IdentityConsoleMailFailed(frappe.ValidationError):
	"""The identity service could not send the invitation e-mail, so it saved no new invitation."""

	http_status_code = 503
	skip_error_log = True
	expected_outage = True


class IdentityConsoleSenderLimit(frappe.ValidationError):
	"""The person has sent as many invitation e-mails as one day allows."""

	http_status_code = 429


class IdentityConsolePersonLimit(frappe.ValidationError):
	"""The invited person has got as many invitation e-mails as one day allows."""

	http_status_code = 429


class IdentityConsoleMailRefused(frappe.ValidationError):
	"""The invited address takes no e-mail of the identity service. Trying again changes nothing."""

	http_status_code = 400


class IdentityConsoleApplicationDisabled(frappe.ValidationError):
	http_status_code = 400
