"""Public functions of the `kimlik` module for other modules (module boundary: `platform_core.kimlik.api`).

Mobile endpoints (platform-core-mobil) authenticate with a Keycloak access token of the mobile client.
The `auth_hooks` entry `service_token.validate` calls `authenticate_mobile_request()` for paths under
`MOBILE_PATH_PREFIX`; on success `frappe.local.mobile_identity` describes the caller (AU-3, AU-4, AU-5).
"""

import re
from collections.abc import Sequence

import frappe
from frappe import _

from platform_core.identity import (
	helpers,
	jwks,
	oidc_endpoints,
	parental_consent,
	site_membership,
	site_settings,
	support_access,
)
from platform_core.identity.exceptions import KeycloakKeysUnavailable, ServiceTokenRejected


def mcp_oauth_config() -> dict | None:
	"""Return active MCP OAuth settings for this tenant site, or None when closed."""
	from platform_core.identity import mcp_tokens

	return mcp_tokens.mcp_oauth_config()


def verify_mcp_token(token: str) -> dict:
	"""Verify an external MCP bearer token against this site's identity settings."""
	from platform_core.identity import mcp_tokens

	return mcp_tokens.verify_mcp_token(token)


LEEWAY = 30
MOBILE_SCOPE = "mobile"
LINK = "PLT Identity Link"
DEFAULT_MOBILE_AZP = ("mobile",)
INSTALLATION_HEADER = "X-Platform-Installation"
INSTALLATION_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")


def is_site_member(user: str | None) -> bool:
	"""True when `user` is an active member of this site's company (CC-10, CC-46).

	The same decision as sign-in: a site without a company setting checks no membership.
	"""
	return site_membership.may_open_session(user)


def mobile_azp() -> frozenset[str]:
	"""Keycloak client ids allowed to call mobile endpoints (site setting `kimlik_mobil_azp`)."""
	value = frappe.conf.get("kimlik_mobil_azp") or list(DEFAULT_MOBILE_AZP)
	if isinstance(value, str):
		value = [value]
	return frozenset(value)


def require_service_token(*azp: str) -> dict:
	"""Called inside a service endpoint of another module. 403 unless a verified service token of `azp` came.

	The endpoint path must be listed in `service_token.OTHER_SERVICE_ENDPOINTS`, otherwise the
	auth hook never reads the token. A browser session never carries service claims (CC-P193).
	"""
	from platform_core.identity import service_token

	return service_token.require_service(*azp)


def is_mobile_path(path: str) -> bool:
	return path.startswith(helpers.MOBILE_PATH_PREFIX)


def verify_mobile_token(token: str) -> dict:
	"""Verifies a mobile access token and resolves the Frappe user. Raises `ServiceTokenRejected` (401).

	Checks: RS256 signature, `iss`, single `aud` (this site's client), `azp` in the mobile list, `exp`
	with 30 s leeway, the `mobile` scope, an existing `(iss, sub)` link and an enabled user.
	"""
	from oidc_verify import TokenError, verify_access_token

	settings = site_settings.get()
	if settings.other_provider:
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format("no_service"))
	jwks_url = oidc_endpoints.jwks_url(settings)
	try:
		claims = verify_access_token(
			token,
			cache=jwks.jwks_cache(jwks_url),
			issuer=settings.issuer,
			audience=settings.client_id,
			allowed_azp=mobile_azp(),
			leeway=LEEWAY,
		)
	except TokenError as error:
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format(error.code))
	except Exception as error:
		if not jwks.is_keys_unavailable(error):
			raise
		jwks.report_keys_unavailable(jwks_url)
		frappe.throw(
			_("Identity provider keys are not available.", context="platform_core.identity"),
			KeycloakKeysUnavailable,
		)

	scopes = str(claims.get("scope") or "").split()
	if MOBILE_SCOPE not in scopes:
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format("missing_scope"))
	subject = claims.get("sub")
	if not isinstance(subject, str) or not subject.strip():
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format("malformed"))
	from platform_core.identity import anonymization

	# M-2: one rule for every way in. A deleted identity is refused here as in sign-in.
	if anonymization.is_deleted(settings.issuer, subject.strip()):
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format("deleted_identity"))
	user = frappe.db.get_value(LINK, {"issuer": settings.issuer, "subject": subject.strip()}, "user")
	if not user:
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format("unknown_identity"))
	if not frappe.db.get_value("User", user, "enabled"):
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format("user_disabled"))
	sid = claims.get("sid") if helpers.is_session_id(claims.get("sid")) else ""
	auth_time = claims.get("auth_time")
	# Contract section 3: without an integer auth_time the request is not a phone request.
	if type(auth_time) is not int:
		_refuse(_("Mobile token rejected: {0}", context="platform_core.identity").format("missing_auth_time"))
	issued_at = claims.get("iat")
	# docs/sozlesmeler.md section 3, phone identity: account, scope, site, installation and sid are text,
	# auth_time is the integer token claim.
	# issuer, subject and iat are read in addition by the mobile module (mobil/request.py).
	return {
		"account": user,
		"scope": MOBILE_SCOPE,
		"site": frappe.local.site,
		"installation": _installation(),
		"sid": sid,
		"issuer": settings.issuer,
		"subject": subject.strip(),
		"iat": issued_at if type(issued_at) is int else 0,
		"auth_time": auth_time,
		"azp": claims.get("azp"),
		"expires_at": claims.get("exp"),
	}


def _installation() -> str:
	"""Installation id from the `X-Platform-Installation` header. Text in a fixed shape, otherwise empty.

	docs/sozlesmeler.md section 3 (phone identity): the header is `X-Platform-Installation`, 1 to 128
	characters of `A-Z`, `a-z`, `0-9`, `_` and `-`. A missing or malformed header gives an empty text.
	The value carries no authority; the mobile module checks the installation against its own records.
	"""
	value = frappe.get_request_header(INSTALLATION_HEADER) or ""
	return value if INSTALLATION_PATTERN.fullmatch(value) else ""


def authenticate_mobile_request(token: str) -> None:
	"""Sets the request user from a mobile token and records `frappe.local.mobile_identity`."""
	identity = verify_mobile_token(token)
	form_dict = frappe.local.form_dict
	frappe.set_user(identity["account"])
	frappe.local.form_dict = form_dict
	frappe.local.mobile_identity = identity


def _refuse(message: str) -> None:
	frappe.throw(message, ServiceTokenRejected)


SUPPORT_READ_PTYPES = frozenset({None, "read", "select"})


def _deny_support_access() -> None:
	frappe.throw(
		_("The support session is not authorized.", context="platform_core.identity"),
		frappe.PermissionError,
	)


def support_access_service() -> support_access.SupportAccessService:
	"""Construct `SupportAccessService` wired to the current Frappe site's services."""
	context = support_access.FrappeTenantContext(
		frappe,
		active_membership_reader=site_membership.active_membership,
	)
	store = support_access.FrappeApprovalStore(getattr(frappe, "cache", None))
	records = support_access.FrappeRecordReader(frappe)
	return support_access.SupportAccessService(store=store, context=context, records=records)


def is_support_operator(user: str | None) -> bool:
	"""True when `user` is a configured support operator account on this tenant site."""
	if not isinstance(user, str) or not user or user in {"Guest", "Administrator"}:
		return False
	context = support_access.FrappeTenantContext(
		frappe,
		active_membership_reader=site_membership.active_membership,
	)
	return context.is_eligible_operator(user)


def request_support_access(
	*,
	operator: str,
	reason: str,
	scope: Sequence[object],
	expires_at: float,
) -> dict[str, object]:
	"""Submit a record-scoped support access request for institution approval."""
	try:
		approval = support_access_service().submit_request(
			operator=operator,
			reason=reason,
			scope=scope,
			expires_at=expires_at,
		)
	except support_access.SupportAccessDeniedError:
		_deny_support_access()
	return approval.to_dict()


def approve_support_access(approval_id: str) -> dict[str, object]:
	"""Approve a pending support access request as an authorized institution approver."""
	try:
		approval = support_access_service().approve_request(approval_id)
	except support_access.SupportAccessDeniedError:
		_deny_support_access()
	return approval.to_dict()


def revoke_support_access(approval_id: str) -> dict[str, object]:
	"""Revoke an active support access approval immediately."""
	try:
		approval = support_access_service().revoke_request(approval_id)
	except support_access.SupportAccessDeniedError:
		_deny_support_access()
	return approval.to_dict()


def open_support_record(
	*,
	doctype: str,
	record_name: str,
	approval_id: str | None = None,
) -> dict[str, object]:
	"""Open one record in read-only mode under an active institution support approval."""
	try:
		return support_access_service().open_record(
			doctype=doctype,
			record_name=record_name,
			approval_id=approval_id,
		)
	except support_access.SupportAccessDeniedError:
		_deny_support_access()


def support_approval_id(*, doctype: str, record_name: str) -> str | None:
	"""The ID of the signed-in operator's active approval that covers `(doctype, record_name)`.

	None when the caller is not an eligible support operator of this site, or when no active approval
	of this institution and this site names the record. Used by reports opened to the operator (CC-P361).
	"""
	try:
		return support_access_service().require_approval(doctype=doctype, record_name=record_name).approval_id
	except support_access.SupportAccessDeniedError:
		return None


def support_record_allowed(doc: object, ptype: str | None = None, user: str | None = None) -> bool:
	"""True only when support operator `user` holds an active institution approval to read `doc`."""
	if ptype not in SUPPORT_READ_PTYPES:
		return False
	doctype = getattr(doc, "doctype", None)
	record_name = getattr(doc, "name", None)
	if not isinstance(doctype, str) or not isinstance(record_name, str):
		return False
	return support_access_service().allows_record(
		doctype=doctype,
		record_name=record_name,
		operation="read",
		user=user,
	)


def support_allowed_record_names(doctype: str, user: str | None = None) -> tuple[str, ...]:
	"""Record names of `doctype` covered by active institution approvals for support operator `user`."""
	return support_access_service().allowed_record_names(doctype=doctype, user=user)


def digital_consent_age_policy() -> parental_consent.DigitalConsentAgePolicy:
	"""Construct `DigitalConsentAgePolicy` wired to the current site's country and rule configuration."""
	return parental_consent.default_age_policy()


def parental_consent_service() -> parental_consent.ParentalConsentService:
	"""Construct `ParentalConsentService` wired to the current Frappe site's store and mailer."""
	return parental_consent.default_parental_consent_service()


def may_process_personal_data(user: str | None) -> bool:
	"""True when `user` is permitted to use features that process personal data (CC-P325)."""
	return parental_consent.may_process_personal_data(user)


def require_personal_data_consent(user: str | None = None) -> None:
	"""Raise `ParentalConsentRequired` (403) when `user` awaits verified parental consent (CC-P325)."""
	parental_consent.require_personal_data_consent(user)
