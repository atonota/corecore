"""Sign-out: closes the Frappe session, builds the Keycloak logout address, handles back-channel logout (G-58)."""

import json
import time

import frappe
from frappe import _
from frappe.sessions import delete_session
from frappe.utils import get_datetime, now_datetime

from platform_core.identity import (
	helpers,
	jwks,
	keycloak_session,
	oidc_endpoints,
	session_policy,
	sign_in,
	site_settings,
)
from platform_core.identity.api import mobile_azp
from platform_core.identity.exceptions import InvalidLogoutToken, KeycloakKeysUnavailable
from platform_core.session_storage import stored_sid, stored_sid_argument

LEEWAY = 30
BATCH = 100
LOGOUT_REASON = "Logged out by identity provider"
LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
JTI_PREFIX = "identity_logout_jti"


def logout_current_session() -> dict:
	"""Closes the Frappe session and returns the Keycloak logout address.

	There is no `id_token_hint`: the ID token is not kept after sign-in.
	"""
	settings = site_settings.get()
	keycloak_sid = frappe.session.data.get("keycloak_sid")
	sid, user = frappe.session.sid, frappe.session.user
	if helpers.is_session_id(keycloak_sid):
		sign_in.forget_keycloak_session(keycloak_sid, sid)
		# CC-07: the back-channel token that follows closes nothing on other devices.
		sign_in.remember_local_sign_out(keycloak_sid)
	# The renewed refresh token and the check state must not outlive the session (G-163).
	keycloak_session.forget(sid)
	frappe.local.login_manager.logout()
	session_policy.forget_session(sid, user)
	return {"logout_url": oidc_endpoints.end_session_url(settings, settings.panel_url)}


def handle_logout_token(logout_token: object, close_mobile_session=None) -> dict:
	"""Verifies the logout token and closes the matching Frappe sessions.

	The token audience is this site's client or a phone client (`kimlik_mobil_azp`). A phone token
	closes only the phone session: `close_mobile_session(sid, subject)` denies it at once and returns
	the number of closed installations (G-163). The mobile module owns that closure, so the caller
	passes it in.
	"""
	frappe.local.response_headers["Cache-Control"] = "no-store"
	sign_in.guard_guest_request()
	if frappe.session.user != "Guest":
		_reject(_("Back-channel logout must not carry a session cookie.", context="platform_core.identity"))
	if not isinstance(logout_token, str) or not logout_token:
		_reject(_("Logout token is missing.", context="platform_core.identity"))
	if len(logout_token) > helpers.MAX_TOKEN_LENGTH:
		_reject(_("Logout token rejected: {0}", context="platform_core.identity").format("malformed"))

	from oidc_verify import TokenError, verify_logout_token

	settings = site_settings.get()
	jwks_url = oidc_endpoints.jwks_url(settings)
	audiences = (
		settings.client_id,
		*(sorted(mobile_azp() - {settings.client_id}) if close_mobile_session else ()),
	)
	try:
		for audience in audiences:
			try:
				claims = verify_logout_token(
					logout_token,
					cache=jwks.jwks_cache(jwks_url),
					issuer=settings.issuer,
					client_id=audience,
					leeway=LEEWAY,
				)
				break
			except TokenError as error:
				# Only the audience may differ between the allowed clients. Any other error is final.
				if error.code != "wrong_audience" or audience == audiences[-1]:
					raise
	except TokenError as error:
		_reject(_("Logout token rejected: {0}", context="platform_core.identity").format(error.code))
	except Exception as error:
		if not jwks.is_keys_unavailable(error):
			raise
		jwks.report_keys_unavailable(jwks_url)
		frappe.throw(
			_("Identity provider keys are not available.", context="platform_core.identity"),
			KeycloakKeysUnavailable,
		)

	_validate_logout_claims(claims)
	_mark_used_or_reject(claims)

	if audience != settings.client_id:
		sid = claims.get("sid")
		if not helpers.is_session_id(sid):
			_reject(_("Logout token rejected: {0}", context="platform_core.identity").format("missing_sid"))
		subject = claims.get("sub")
		return {"closed_sessions": close_mobile_session(sid, subject if isinstance(subject, str) else None)}

	closed = 0
	sid = claims.get("sid")
	if helpers.is_session_id(sid):
		owned = []
		gone = []
		for frappe_sid in sign_in.frappe_sids_for(sid):
			owner = _session_owner(frappe_sid)
			if owner:
				owned.append((frappe_sid, owner))
			else:
				gone.append(frappe_sid)
		closed += _close_sessions(owned)
		for frappe_sid in gone:
			# Another path deleted the row. Its tokens must not outlive it. The open sessions close first.
			keycloak_session.forget(frappe_sid)
		sign_in.forget_keycloak_session(sid)

	subject = claims.get("sub")
	# CC-07: when this site already signed out the session of this `sid`, the token ends only that
	# session. The `sub` fallback is for a lost index, not for the member's other devices.
	known_sign_out = helpers.is_session_id(sid) and sign_in.signed_out_locally(sid)
	if closed == 0 and not known_sign_out and isinstance(subject, str) and subject:
		user = frappe.db.get_value(
			"PLT Identity Link", {"issuer": settings.issuer, "subject": subject}, "user"
		)
		if user:
			closed += _close_sessions(sessions_for_user_before(user, int(claims["iat"])), stored=True)

	return {"closed_sessions": closed}


def _validate_logout_claims(claims: dict) -> None:
	"""OpenID Connect Back-Channel Logout 1.0, section 2.4: exp and jti are required, the event value
	is a JSON object and sid, when present, is a string. `oidc_verify.verify_logout_token` enforces these
	claims too; this second check stays as defence in depth."""
	if not isinstance(claims.get("exp"), int | float) or isinstance(claims.get("exp"), bool):
		_reject(_("Logout token rejected: {0}", context="platform_core.identity").format("missing_exp"))
	jti = claims.get("jti")
	if not isinstance(jti, str) or not jti.strip():
		_reject(_("Logout token rejected: {0}", context="platform_core.identity").format("missing_jti"))
	events = claims.get("events")
	if not isinstance(events, dict) or not isinstance(events.get(LOGOUT_EVENT), dict):
		_reject(_("Logout token rejected: {0}", context="platform_core.identity").format("not_logout_token"))
	if "sid" in claims and not isinstance(claims["sid"], str):
		_reject(_("Logout token rejected: {0}", context="platform_core.identity").format("malformed"))


def _mark_used_or_reject(claims: dict) -> None:
	"""Replay protection: a `jti` is accepted once until the token expires (plus leeway)."""
	ttl = max(int(claims["exp"] - time.time()) + LEEWAY, 1)
	key = frappe.cache.make_key(f"{JTI_PREFIX}:{helpers.sha256_hex(claims['jti'])}")
	if not frappe.cache.set(key, "1", ex=ttl, nx=True):
		_reject(_("Logout token rejected: {0}", context="platform_core.identity").format("replayed"))


def _close_sessions(sessions: list[tuple[str, str]], *, stored: bool = False) -> int:
	"""Closes the sessions and clears the bootstrap cache once per user, not once per session.

	The bootstrap cleanup searches the shared Redis. Repeating it for every session of one user only
	adds load (AJA-3292).
	"""
	users = {}
	try:
		for sid, user in sessions:
			argument = stored_sid_argument(sid) if stored else {"sid": sid}
			delete_session(user=user, reason=LOGOUT_REASON, **argument)
			users[user] = None
			session_policy.forget_session(sid, user, forget_bootstrap=False, stored=stored)
			keycloak_session.forget(sid, stored=stored)
	finally:
		for user in users:
			session_policy.forget_user_cache(user)
	return len(sessions)


def _session_owner(frappe_sid: str) -> str | None:
	"""User of an open Frappe session, or None when the session is already closed."""
	sessions = frappe.qb.DocType("Sessions")
	rows = frappe.qb.from_(sessions).select(sessions.user).where(sessions.sid == stored_sid(frappe_sid)).run()
	return rows[0][0] if rows else None


def sessions_for_user_before(user: str, iat: int) -> list[tuple[str, str]]:
	"""Sessions of the user that were created before the logout token was issued. A replayed or
	delayed token therefore never closes a session that was opened after it.

	Important finding 3 in the merge review: read through the last page. Without a page cap, newer
	sessions cannot hide an older session that should be closed.
	"""
	sessions = frappe.qb.DocType("Sessions")
	now = now_datetime()
	selected = []
	page = 0
	while True:
		rows = (
			frappe.qb.from_(sessions)
			.select(sessions.sid, sessions.user, sessions.sessiondata)
			.where(sessions.user == user)
			.orderby(sessions.lastupdate)
			.orderby(sessions.sid)
			.limit(BATCH)
			.offset(page * BATCH)
			.run()
		)
		for sid, owner, raw in rows:
			created = _created_epoch(raw, now)
			# `iat` has second precision; a session opened within that same second is treated as older.
			if created is None or created < iat + 1:
				selected.append((sid, owner))
		if len(rows) < BATCH:
			break
		page += 1
	return selected


def _created_epoch(raw: str | None, now) -> float | None:
	"""Session creation time as a UNIX timestamp, derived from the age of the session record."""
	try:
		creation = json.loads(raw or "{}").get("creation")
	except ValueError:
		return None
	if not creation:
		return None
	age = (now - get_datetime(creation)).total_seconds()
	return time.time() - age


def _reject(message: str) -> None:
	frappe.throw(message, InvalidLogoutToken)
