"""Sign-in through this app's own Keycloak callback (docs/sozlesmeler.md, section 5).

Frappe's built-in `login_via_keycloak` is not used: it does not bind `state` to the browser and it
drops the ID token, so the Keycloak session id is lost. This module

- starts the login: random browser token in an HttpOnly cookie, `state`, PKCE verifier and `nonce`
  stored server side for 600 seconds (`get_login_url`),
- finishes it: the state record is read and deleted in one atomic step (Redis GETDEL), the cookie
  hash must match, the code is exchanged with the PKCE verifier, the ID token is verified with
  `oidc_verify.verify_id_token` including `nonce`, the user is resolved by `(iss, sub)` (AU-4, G-120)
  and the Keycloak `sid` is written into the Frappe session record.
"""

import hmac
import json
import secrets
import time

import frappe
import frappe.sessions
from frappe import _
from frappe.translate import get_all_languages
from frappe.utils import get_url

from platform_core.identity import (
	console_address,
	helpers,
	identity_provider,
	keycloak_session,
	oidc_endpoints,
	session_policy,
	site_membership,
	site_settings,
)
from platform_core.identity.exceptions import (
	IdentityProviderUnavailable,
	InvalidRedirect,
	KeycloakLoginNotConfigured,
	KeycloakSettingsMissing,
	PayloadTooLarge,
)
from platform_core.identity.sign_in_turn import take_sign_in_turn
from platform_core.locale_chain import is_open_language

LINK_DOCTYPE = "PLT Identity Link"
STATE_PREFIX = "identity_login_state"
STATE_TTL = 600
COOKIE_NAME = "identity_login"
SECURE_COOKIE_NAME = "__Host-identity_login"
EXCHANGE_TIMEOUT = 10
# G-163 item 1: users with this role sign in only with `acr=admin` (passkey or hardware key at Keycloak).
ADMIN_ROLE = "System Manager"


class SignInRefusedError(Exception):
	"""Stops the browser flow with an HTTP status and a message safe to show."""

	def __init__(self, status: int, message: str):
		super().__init__(message)
		self.status = status
		self.message = message


class TenantAccountMissingError(SignInRefusedError):
	"""The verified identity has no account on this tenant."""


class ExchangeFailedError(Exception):
	"""The token endpoint did not return a token. The response body is never logged."""


def guard_guest_request(max_bytes: int = helpers.MAX_GUEST_BODY_BYTES) -> None:
	"""Guest endpoints refuse oversized bodies before doing any work (AU-14, review item O9)."""
	request = getattr(frappe.local, "request", None)
	length = getattr(request, "content_length", None) if request is not None else None
	if length and length > max_bytes:
		frappe.throw(_("Request body is too large.", context="platform_core.identity"), PayloadTooLarge)


def build_login_url(
	redirect_to: str | None = None,
	force_login: bool = False,
	acr_values: str | None = None,
	max_age: int | None = None,
	provider: str | None = None,
	link_subject: str | None = None,
) -> dict:
	"""Builds the Keycloak authorize address and binds the attempt to this browser.

	`force_login` adds `prompt=login`: Keycloak asks for the credentials even with an open session (O-25).
	`acr_values` asks for a level of authentication, `max_age=0` for a sign-in made during this attempt
	(G-163). Both are stored with the attempt and checked in the callback.
	`provider` is an alias the caller has checked against the open platforms (AJA-473).
	Without `link_subject` it adds `kc_idp_hint`: the browser goes straight to the platform.
	With `link_subject` it adds `kc_action=idp_link:<provider>`: Keycloak links the platform to the
	signed-in person. The callback accepts only an ID token of that same subject.
	"""
	guard_guest_request()
	if redirect_to and not helpers.is_safe_redirect(redirect_to):
		frappe.throw(
			_("Redirect target must be a relative path on this site.", context="platform_core.identity"),
			InvalidRedirect,
		)
	try:
		settings = site_settings.get()
	except KeycloakSettingsMissing:
		frappe.throw(
			_("Sign in with the identity provider is not configured.", context="platform_core.identity"),
			KeycloakLoginNotConfigured,
		)

	if settings.other_provider and force_login and max_age is None:
		# OpenID Connect Core 2: `auth_time` is only guaranteed when `max_age` is requested.
		max_age = 0
	browser_token = secrets.token_urlsafe(32)
	state = secrets.token_urlsafe(32)
	code_verifier = secrets.token_urlsafe(64)
	nonce = secrets.token_urlsafe(32)
	_save_state(
		state,
		{
			"browser": helpers.sha256_hex(browser_token),
			"verifier": code_verifier,
			"nonce": nonce,
			"redirect_to": redirect_to or "",
			"force_login": bool(force_login),
			"acr_values": acr_values or "",
			"max_age": max_age,
			"link_subject": link_subject or "",
			"started_at": int(time.time()),
		},
	)
	extra = {}
	if provider and settings.other_provider:
		# `kc_*` parameters and linked platforms belong to idpass. Another provider has no such service.
		frappe.throw(
			_("Sign in with the identity provider is not configured.", context="platform_core.identity"),
			KeycloakLoginNotConfigured,
		)
	if provider and link_subject:
		extra["kc_action"] = f"idp_link:{provider}"
	elif provider:
		extra["kc_idp_hint"] = provider
	frappe.local.cookie_manager.set_cookie(
		_cookie_name(), browser_token, max_age=STATE_TTL, httponly=True, samesite="Lax"
	)
	return {
		"login_url": oidc_endpoints.authorize_url(
			settings,
			callback_url(),
			state,
			nonce,
			helpers.code_challenge(code_verifier),
			prompt="login" if force_login else None,
			acr_values=acr_values,
			max_age=max_age,
			extra=extra,
			extra_scopes=console_address.sign_in_scopes(),
		),
		"brand_name": settings.brand_name,
		"label": _("Sign in with {0}", context="platform_core.identity").format(settings.brand_name),
	}


def complete_callback(code: str | None, state: str | None, error: str | None = None) -> str:
	"""Finishes the sign-in. Returns the redirect target. Raises `SignInRefusedError` on any refusal."""
	guard_guest_request()
	if error:
		raise SignInRefusedError(
			400,
			_("The identity provider refused or cancelled the sign-in.", context="platform_core.identity"),
		)
	if not isinstance(state, str) or not state or not isinstance(code, str) or not code:
		raise SignInRefusedError(
			400, _("The sign-in response is incomplete.", context="platform_core.identity")
		)
	if len(state) > helpers.MAX_STATE_LENGTH or len(code) > helpers.MAX_CODE_LENGTH:
		raise SignInRefusedError(
			400, _("The sign-in response is incomplete.", context="platform_core.identity")
		)

	record = _pop_state(state)
	if record is None:
		raise SignInRefusedError(
			400,
			_(
				"This sign-in attempt is unknown, expired or already used. Please try again.",
				context="platform_core.identity",
			),
		)
	browser_token = frappe.request.cookies.get(_cookie_name()) if frappe.request else None
	if not browser_token:
		raise SignInRefusedError(
			400,
			_(
				"The sign-in cookie is missing. Please start again in this browser.",
				context="platform_core.identity",
			),
		)
	if not hmac.compare_digest(helpers.sha256_hex(browser_token), record.get("browser", "")):
		raise SignInRefusedError(
			403, _("This sign-in was started in a different browser.", context="platform_core.identity")
		)

	try:
		settings = site_settings.get()
	except KeycloakSettingsMissing as error:
		raise SignInRefusedError(
			503, _("Sign in with the identity provider is not configured.", context="platform_core.identity")
		) from error

	provider = identity_provider_for(settings)
	try:
		identity = provider.verify(code, record)
	except identity_provider.IdentityNotVerifiedError as refusal:
		raise SignInRefusedError(refusal.status, refusal.message) from refusal
	if not isinstance(identity, identity_provider.VerifiedIdentity):
		# CC-198: only a verified identity object of the provider interface opens a session.
		raise SignInRefusedError(
			400, _("The identity provider did not verify the sign-in.", context="platform_core.identity")
		)
	if not hmac.compare_digest(identity.issuer, settings.issuer):
		# CC-198: the identity must come from the provider of this company's site.
		raise SignInRefusedError(
			403, _("This identity belongs to a different organisation.", context="platform_core.identity")
		)
	claims = dict(identity.claims)
	tokens = dict(identity.tokens)

	if record.get("link_subject") and not hmac.compare_digest(
		str(claims.get("sub", "")), record["link_subject"]
	):
		# AJA-473: a link attempt is finished by the person who started it, or by no one.
		raise SignInRefusedError(
			403,
			_("This account link was finished by a different person.", context="platform_core.identity"),
		)
	user = resolve_user(settings.issuer, claims)
	if record.get("link_subject") and frappe.session.user == user:
		# AJA-473: the link is done and the panel session of the same person stays open. No new session.
		frappe.db.commit()
		frappe.local.cookie_manager.delete_cookie(_cookie_name())
		return record.get("redirect_to") or settings.panel_url
	if not site_membership.may_open_session(user):
		# CC-22: the verified identity opens a session only with an active membership of this site's
		# company. The sign-in never creates a membership. The refusal rolls back the new identity link.
		# CC-P180: a Keycloak-only site without a company setting refuses every user but Administrator.
		if site_membership.company_missing():
			message = _(
				"This site has no company identity. Sign-in is closed.", context="platform_core.identity"
			)
		else:
			message = _("You have no active membership in this company.", context="platform_core.identity")
		raise SignInRefusedError(403, message)
	needs_admin = is_admin(user)
	decision = session_policy.check_fresh_authentication(user, claims, record)
	if record.get("max_age") == 0 and not session_policy.fresh_for_attempt(claims, record):
		# G-163 item 2: a re-authentication for a sensitive operation must be made during this attempt.
		decision = "refuse"
	if decision != "ok" and _staff_login_enabled():
		# AJA-3446: the verified token already shows the current staff groups. Remove lost roles and an
		# active HD Agent now, under the identity lock. New roles wait for the fresh authentication.
		from platform_core.identity.staff import revoke_staff

		_lock_identity_for_sign_in(settings.issuer, claims, user)
		revoke_staff(user, claims)
	if decision == "refuse":
		# O-25: the forced attempt must bring an authentication made during that attempt.
		raise SignInRefusedError(
			403,
			_("The identity provider did not confirm a fresh sign-in.", context="platform_core.identity"),
		)
	if decision == "force":
		# O-25: an employee idle for the limit authenticates again; the open Keycloak cookie does not count.
		return build_login_url(
			record.get("redirect_to") or None,
			force_login=True,
			acr_values=helpers.ADMIN_ACR if needs_admin else (record.get("acr_values") or None),
			max_age=record.get("max_age"),
		)["login_url"]
	if needs_admin and claims.get("acr") != helpers.ADMIN_ACR:
		# G-163 item 1: a site administrator needs a strong key. No session opens without `acr=admin`.
		if record.get("acr_values") == helpers.ADMIN_ACR:
			raise SignInRefusedError(
				403,
				_(
					"A site administrator must sign in with a passkey or a security key.",
					context="platform_core.identity",
				),
			)
		return build_login_url(
			record.get("redirect_to") or None,
			force_login=bool(record.get("force_login")),
			acr_values=helpers.ADMIN_ACR,
			max_age=record.get("max_age"),
		)["login_url"]
	_lock_identity_for_sign_in(settings.issuer, claims, user)
	if _staff_login_enabled():
		from platform_core.identity.staff import synchronize_staff

		synchronize_staff(user, claims)
	# Frappe opens the session before the account is rechecked. Defer both activity markers.
	frappe.flags.identity_sign_in_pending = True
	try:
		frappe.local.login_manager.login_as(user)
	finally:
		frappe.flags.pop("identity_sign_in_pending", None)
	# Frappe commits right after it inserts the session row (frappe/sessions.py:301), which ends the lock.
	# Take it again and check once more: a deletion that ran in between has closed this session too.
	try:
		_lock_identity_for_sign_in(settings.issuer, claims, user)
	except Exception:
		# The failed recheck cannot roll back the session that login_as already committed.
		frappe.db.rollback()
		_close_new_session()
		raise
	adopt_token_locale(user, claims)
	frappe.local.session.data.update(helpers.session_claims(claims, settings.issuer))
	frappe.local.session.data.update(session_policy.session_auth_time(claims))
	# CC-06: the verified identity becomes a session of this site's member. Other sites refuse it.
	frappe.local.session.data.update(session_policy.site_binding(user))
	# G-163 item 3: the encrypted refresh token lets each cookie request ask Keycloak about its session.
	# Another provider's token is not kept: its session has a fixed lifetime instead (decision 0046).
	frappe.local.session.data.update(
		keycloak_session.session_values(None if settings.other_provider else tokens.get("refresh_token"))
	)
	frappe.local.session.data["session_expiry"] = session_policy.effective_idle_timeout()
	remember_keycloak_session(claims.get("sid"), frappe.session.sid)
	# Frappe skips the CSRF check while the session has no token (frappe/auth.py:92). Create it now,
	# so the first write after sign-in already needs the X-Frappe-CSRF-Token header.
	frappe.sessions.get_csrf_token()
	frappe.local.session_obj.update(force=True)
	# V-2: the callback is a GET request, and Frappe does not commit GET requests on its own.
	frappe.db.commit()
	session_policy.mark_activity(frappe.session.sid, user)
	keycloak_session.remember_sign_in(frappe.session.sid)
	frappe.local.cookie_manager.delete_cookie(_cookie_name())
	return record.get("redirect_to") or settings.panel_url


def is_admin(user: str) -> bool:
	"""G-163 item 1: the System Manager role needs the `admin` level (Keycloak role `platform-admin`)."""
	return ADMIN_ROLE in frappe.get_roles(user)


def adopt_token_locale(user: str, claims: dict) -> None:
	"""GILT step 5d: an empty Frappe language takes the verified ID token `locale` claim.

	Only an enabled Language record code of an open language is written. A language the user
	already has never changes.
	"""
	locale = claims.get("locale")
	if not is_open_language(locale) or locale not in get_all_languages():
		return
	if frappe.db.get_value("User", user, "language"):
		return
	# `set_value` also clears the cached User document that sessions read the language from.
	frappe.db.set_value("User", user, "language", locale, update_modified=False)


def _lock_identity_for_sign_in(issuer: str, claims: dict, user: str) -> None:
	"""Merge review E1: sign-in and deletion take the same identity lock.

	The lock is held until the callback commits, so the session row exists before a deletion can run.
	A new transaction starts first: locking reads then see the latest committed rows. The account state
	is read again under the lock. Frappe's `login_as` does not check it (frappe/auth.py:357).
	"""
	from platform_core.identity import anonymization

	# `lock_identity` reads the link before it locks the user row. So the user row is locked here first.
	take_sign_in_turn(user)
	link, record = anonymization._lock_identity_with_retry(issuer, claims["sub"].strip(), require_key=False)
	refused = record or not link or link.user != user
	if not refused and not frappe.db.get_value("User", user, "enabled", for_update=True):
		refused = True
	if refused:
		raise SignInRefusedError(403, _("This user is disabled.", context="platform_core.identity"))


def _close_new_session() -> None:
	from frappe.auth import clear_cookies
	from frappe.sessions import delete_session

	sid = frappe.session.sid
	# Frappe stages these fields before the final identity check.
	for field in ("message", "home_page", "full_name", "redirect_to"):
		frappe.local.response.pop(field, None)
	frappe.local.cookie_manager.cookies.clear()
	clear_cookies()
	frappe.local.cookie_manager.delete_cookie(_cookie_name())
	user = frappe.session.user
	try:
		if sid and sid != "Guest":
			# The session row goes first. A failing cache cleanup cannot leave the refused session open.
			delete_session(sid, reason="Sign-in identity recheck failed")
			try:
				session_policy.forget_session(sid, user)
				keycloak_session.forget(sid)
			except Exception:
				# The cache keys expire on their own (O-73). The caller re-raises the recheck error.
				frappe.log_error(
					title=_("Sign-in session cache cleanup failed", context="platform_core.identity")
				)
	finally:
		frappe.set_user("Guest")


def _staff_login_enabled() -> bool:
	# AJA-3485: one reader for the switch. Text such as "1" counts, an unknown value refuses.
	from platform_core.identity.staff import login_enabled

	return login_enabled()


def resolve_user(issuer: str, claims: dict) -> str:
	"""Finds the Frappe user for `(iss, sub)`. Creates the first link only with a verified e-mail."""
	if _staff_login_enabled():
		from platform_core.identity.staff import resolve_staff_user

		return resolve_staff_user(issuer, claims)
	subject = claims.get("sub")
	if not isinstance(subject, str) or not subject.strip():
		raise SignInRefusedError(
			400, _("The identity provider did not send a subject.", context="platform_core.identity")
		)
	subject = subject.strip()
	email = (claims.get("email") or "").strip().lower() if isinstance(claims.get("email"), str) else ""
	from platform_core.identity import anonymization

	if anonymization.is_deleted(issuer, subject):
		raise SignInRefusedError(403, _("This user is disabled.", context="platform_core.identity"))

	user = frappe.db.get_value(LINK_DOCTYPE, {"issuer": issuer, "subject": subject}, "user")
	if not user:
		if not email or not frappe.db.exists("User", email):
			raise TenantAccountMissingError(
				403,
				_(
					"There is no account for this e-mail address. Sign-up is closed.",
					context="platform_core.identity",
				),
			)
		if frappe.db.exists(LINK_DOCTYPE, {"issuer": issuer, "user": email}):
			raise SignInRefusedError(
				403,
				_("This user is already linked to a different identity.", context="platform_core.identity"),
			)
		if not helpers.email_verified(claims):
			raise SignInRefusedError(
				403,
				_(
					"The e-mail address is not verified by the identity provider.",
					context="platform_core.identity",
				),
			)
		if not frappe.db.get_value("User", email, "enabled"):
			raise SignInRefusedError(403, _("This user is disabled.", context="platform_core.identity"))
		create_link(issuer, subject, email)
		return email

	if email and email != user.lower():
		# The identity is linked, but the provider now reports another user's address (AU-4: refuse on mismatch).
		raise SignInRefusedError(
			403, _("This identity is linked to a different user.", context="platform_core.identity")
		)
	if not frappe.db.get_value("User", user, "enabled"):
		raise SignInRefusedError(403, _("This user is disabled.", context="platform_core.identity"))
	return user


def create_link(issuer: str, subject: str, user: str) -> str:
	"""Creates the identity link and returns its name.

	G-4: `ignore_permissions` is justified because the request runs as Guest and the target user comes from
	the identity provider's verified token, not from client input. The flag stays on the local document only.
	"""
	doc = frappe.new_doc(LINK_DOCTYPE)
	doc.update({"issuer": issuer, "subject": subject, "user": user})
	from frappe.database.database import savepoint

	inserted = False
	with savepoint(catch=(frappe.UniqueValidationError, frappe.DuplicateEntryError)):
		# ignore-permissions: login callback runs as Guest; target user comes from the verified identity provider token, not client input.
		doc.insert(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions
		inserted = True
	if inserted:
		return doc.name
	# V-8: never accept an unseen winner. MariaDB can reject a locking read from this older snapshot.
	existing = frappe.db.get_value(
		LINK_DOCTYPE, {"issuer": issuer, "subject": subject}, ["name", "user"], as_dict=True
	)
	if existing and existing.user == user:
		return existing.name
	if not existing:
		raise SignInRefusedError(
			403, _("The identity link changed. Try again.", context="platform_core.identity")
		)
	raise SignInRefusedError(
		403, _("This identity is linked to a different user.", context="platform_core.identity")
	)


def identity_provider_for(settings) -> identity_provider.IdentityProvider:
	"""The identity provider of this site (CC-198): idpass, or the provider of `identity_oidc_issuer`."""
	return identity_provider.KeycloakIdentityProvider(
		settings, exchange_code, ExchangeFailedError, callback_url()
	)


def exchange_code(settings, code: str, code_verifier: str, redirect_uri: str) -> dict:
	"""Exchanges the authorization code at the token endpoint. Only the configured Keycloak is called (G-13)."""
	import requests

	try:
		token_endpoint = oidc_endpoints.token_url(settings)
	except IdentityProviderUnavailable as error:
		raise ExchangeFailedError("discovery failed") from error
	try:
		response = requests.post(
			token_endpoint,
			data={
				"grant_type": "authorization_code",
				"code": code,
				"redirect_uri": redirect_uri,
				"client_id": settings.client_id,
				"client_secret": settings.client_secret,
				"code_verifier": code_verifier,
			},
			headers={"Accept": "application/json"},
			timeout=EXCHANGE_TIMEOUT,
			# G-146, O-58: the token endpoint is pinned; a redirect is a failure.
			allow_redirects=False,
		)
	except requests.RequestException as error:
		raise ExchangeFailedError("request failed") from error
	if response.status_code != 200:
		raise ExchangeFailedError(f"status {response.status_code}")
	try:
		return response.json()
	except ValueError as error:
		raise ExchangeFailedError("invalid json") from error


def callback_url() -> str:
	return get_url(helpers.CALLBACK_PATH)


def switch_account_url() -> str:
	settings = site_settings.get()
	return oidc_endpoints.end_session_url(settings, get_url(helpers.SWITCH_ACCOUNT_PATH))


SID_INDEX_PREFIX = "kimlik_kc_sid"
SIGNED_OUT_PREFIX = "identity_signed_out_sid"


def _sid_index_name(keycloak_sid: str) -> str:
	"""Unprefixed name of the index set. RedisWrapper prefixes it itself in `sadd`, `smembers`, `srem`,
	`expire_key` and `delete_value` (frappe/utils/redis_wrapper.py:365). One spelling for every call (T-4).
	"""
	return f"{SID_INDEX_PREFIX}:{helpers.sha256_hex(keycloak_sid)}"


def remember_keycloak_session(keycloak_sid: object, frappe_sid: str) -> None:
	"""Indexed lookup for back-channel logout: Keycloak sid -> Frappe sids (review item K9).

	The index lives in Redis for the session lifetime. If it is lost, the logout falls back to the
	`sub` claim, which closes the user's sessions opened before the token (see sign_out.py).
	"""
	if not helpers.is_session_id(keycloak_sid) or not frappe_sid:
		return
	from frappe.sessions import get_expiry_in_seconds

	name = _sid_index_name(keycloak_sid)
	frappe.cache.sadd(name, frappe_sid)
	frappe.cache.expire_key(name, get_expiry_in_seconds())


def frappe_sids_for(keycloak_sid: str) -> list[str]:
	members = frappe.cache.smembers(_sid_index_name(keycloak_sid)) or set()
	return sorted(m.decode() if isinstance(m, bytes) else str(m) for m in members)


def forget_keycloak_session(keycloak_sid: str, frappe_sid: str | None = None) -> None:
	name = _sid_index_name(keycloak_sid)
	if frappe_sid:
		frappe.cache.srem(name, frappe_sid)
	else:
		frappe.cache.delete_value(name)


def _signed_out_key(keycloak_sid: str) -> str:
	return f"{SIGNED_OUT_PREFIX}:{helpers.sha256_hex(keycloak_sid)}"


def remember_local_sign_out(keycloak_sid: object) -> None:
	"""Notes that this site already closed the Frappe session of this Keycloak session (CC-07).

	After the local sign-out Keycloak sends a back-channel logout token with the same `sid`. The index
	no longer names a Frappe session for it. Without this note the logout would fall back to the `sub`
	claim and close the member's sessions on other devices too.
	"""
	if not helpers.is_session_id(keycloak_sid):
		return
	from frappe.sessions import get_expiry_in_seconds

	frappe.cache.set_value(_signed_out_key(keycloak_sid), 1, expires_in_sec=get_expiry_in_seconds())


def signed_out_locally(keycloak_sid: str) -> bool:
	"""True when this site closed the session of this Keycloak session itself (CC-07)."""
	return (
		frappe.cache.get_value(_signed_out_key(keycloak_sid), expires=True, use_local_cache=False) is not None
	)


def _cookie_name() -> str:
	request = getattr(frappe.local, "request", None)
	return SECURE_COOKIE_NAME if request is not None and request.scheme == "https" else COOKIE_NAME


def _state_key(state: str) -> str:
	return frappe.cache.make_key(f"{STATE_PREFIX}:{helpers.sha256_hex(state)}")


def _save_state(state: str, record: dict) -> None:
	frappe.cache.set(_state_key(state), json.dumps(record), ex=STATE_TTL)


def _pop_state(state: str) -> dict | None:
	"""Reads and deletes the state record in one atomic Redis command (GETDEL)."""
	raw = frappe.cache.getdel(_state_key(state))
	if not raw:
		return None
	try:
		record = json.loads(raw)
	except ValueError:
		return None
	return record if isinstance(record, dict) else None
