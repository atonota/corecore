"""The Frappe cookie session follows the Keycloak session, even without a logout notice (G-163, item 3).

Keycloak sends a back-channel logout when its session ends (`sign_out.py`). If that notice is lost, the Frappe
cookie session would stay open. So a cookie request asks Keycloak itself:

- the sign-in keeps the refresh token, encrypted with Frappe's site key (`frappe.utils.password.encrypt`),
- `session_policy.before_request` calls `ensure_active` for every cookie request, background requests included,
- `ensure_active` calls Keycloak's `introspect` endpoint with the refresh token as the `site-tenant1` client,
- the answer is cached for `CACHE_SECONDS`, so most requests do not reach Keycloak,
- `active: false` closes the session at once, the same way the idle timeout does,
- when Keycloak cannot be reached, the last positive answer stays valid for `UNREACHABLE_GRACE_SECONDS`.

The introspection itself never uses `grant_type=refresh_token`: the realm rotates refresh tokens
(`revokeRefreshToken`), and a refresh on every check would replace the token each time.

Design deviation, written into AJA-405: the tenant client's sessions idle out after 3600 seconds
(`client.session.idle.timeout`), and the refresh token expires with them. Introspection alone would then end
every Frappe session one hour after sign-in, also for a user who keeps working. So when Keycloak confirms the
session and the token expires within `REFRESH_BEFORE_EXPIRY_SECONDS`, one request renews it once. A short Redis
lock lets only one request renew. The new token is kept encrypted in Redis, next to the check state.
"""

import secrets
import time

import frappe

from platform_core.identity import helpers, site_settings
from platform_core.session_storage import stored_sid

CACHE_SECONDS = 60
UNREACHABLE_GRACE_SECONDS = 300
REFRESH_BEFORE_EXPIRY_SECONDS = 900
REQUEST_TIMEOUT = 3
REFRESH_LOCK_SECONDS = 30
# Check state and renewed tokens outlive the one-hour idle limit of the session.
KEY_TTL = 86400
# Another OIDC provider is not asked during the session. The person signs in again after this time.
OTHER_PROVIDER_SESSION_SECONDS = 3600
SESSION_TOKEN_FIELD = "keycloak_refresh_token"
SESSION_CHECKED_FIELD = "keycloak_checked_at"
STATE_PREFIX = "kimlik_kc_check"
TOKEN_PREFIX = "kimlik_kc_refresh"
LOCK_PREFIX = "kimlik_kc_refresh_lock"
# The person's own short-lived access token for another service of the platform (decision 0046).
ACCESS_PREFIX = "kimlik_kc_access"
ACCESS_MARGIN_SECONDS = 30
# Only the request that took the lock may remove it. A slow request must not remove the next one's lock.
_UNLOCK = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
# Longer than one grant (connect and read timeout).
RENEWAL_WAIT_SECONDS = 8
# Longer than any grant in flight, so a late answer cannot store a token for a closed session.
CLOSED_PREFIX = "kimlik_kc_closed"
CLOSED_SECONDS = 60


def _log():
	return frappe.logger("platform_core.identity", allow_site=True)


class KeycloakUnreachableError(Exception):
	"""No usable answer from Keycloak. The response body is never logged."""


def encrypt_token(token: str) -> str:
	from frappe.utils.password import encrypt

	return encrypt(token)


def decrypt_token(stored: object) -> str | None:
	if not isinstance(stored, str) or not stored:
		return None
	from frappe.utils.password import decrypt

	try:
		return decrypt(stored)
	except Exception:
		return None


def session_values(refresh_token: object) -> dict:
	"""Values the sign-in writes into the Frappe session record. The token is never stored as plain text."""
	token = refresh_token if isinstance(refresh_token, str) and refresh_token else None
	return {
		SESSION_TOKEN_FIELD: encrypt_token(token) if token else None,
		SESSION_CHECKED_FIELD: int(time.time()),
	}


def remember_sign_in(sid: str) -> None:
	"""The sign-in itself is a positive answer from Keycloak."""
	now = int(time.time())
	save_state(sid, checked_at=now, ok_at=now)


def _state_key(sid: str) -> str:
	return f"{STATE_PREFIX}:{stored_sid(sid)}"


def _closed_mark(stored: str) -> str:
	# The mark outlives the session, so it carries no session number. Newer Frappe versions store a hash of
	# the number already, older ones the number itself (`session_storage.py`).
	return f"{CLOSED_PREFIX}:{helpers.sha256_hex(stored)}"


def _token_key(sid: str) -> str:
	return f"{TOKEN_PREFIX}:{stored_sid(sid)}"


def _access_key(sid: str) -> str:
	return f"{ACCESS_PREFIX}:{stored_sid(sid)}"


def save_state(sid: str, checked_at: int, ok_at: int) -> None:
	frappe.cache.set_value(
		_state_key(sid), {"checked_at": int(checked_at), "ok_at": int(ok_at)}, expires_in_sec=KEY_TTL
	)


def load_state(sid: str) -> dict | None:
	state = frappe.cache.get_value(_state_key(sid), expires=True, use_local_cache=False)
	if not isinstance(state, dict):
		return None
	if type(state.get("checked_at")) is not int or type(state.get("ok_at")) is not int:
		return None
	return state


def forget(sid: str, *, stored: bool = False) -> None:
	"""Deletes what the server keeps for a session. `stored`: the caller holds the id of the session record."""
	key = sid if stored else stored_sid(sid)
	# The mark comes before the deletes. A renewal in flight writes either before them, so its values go
	# here, or after the mark, so it sees the mark and removes its own values (`_store_token`).
	frappe.cache.set_value(_closed_mark(key), 1, expires_in_sec=CLOSED_SECONDS)
	frappe.cache.hdel("session", key)
	for prefix in (STATE_PREFIX, TOKEN_PREFIX, ACCESS_PREFIX):
		frappe.cache.delete_value(f"{prefix}:{key}")


def ensure_active(sid: str, session_data: dict, renew: bool = True) -> bool:
	"""False when the Frappe session must close. Sessions not opened through Keycloak are not checked.

	`renew=False` for background requests: polling must not keep the Keycloak session alive.
	"""
	if not session_data.get("keycloak_sub"):
		return True
	now = int(time.time())
	if other := site_settings.other_issuer():
		signed_in = session_data.get(SESSION_CHECKED_FIELD)
		return (
			session_data.get("keycloak_iss") == other
			and type(signed_in) is int
			and 0 <= now - signed_in < OTHER_PROVIDER_SESSION_SECONDS
		)
	state = load_state(sid)
	if (
		state
		and 0 <= now - state["checked_at"] < CACHE_SECONDS
		and now - state["ok_at"] <= UNREACHABLE_GRACE_SECONDS
	):
		return True
	token = _current_token(sid, session_data)
	if not token:
		return False
	last_ok = state["ok_at"] if state else session_data.get(SESSION_CHECKED_FIELD)
	last_ok = last_ok if type(last_ok) is int else 0
	try:
		introspection = introspect(token)
		if not _confirms(introspection, session_data):
			# Another request may have renewed the token while this one asked Keycloak about the old one.
			newer = _token_after_renewal(sid, session_data, token)
			if not newer or newer == token:
				return False
			token, introspection = newer, introspect(newer)
			if not _confirms(introspection, session_data):
				return False
	except KeycloakUnreachableError:
		save_state(sid, checked_at=now, ok_at=last_ok)
		return bool(last_ok) and now - last_ok <= UNREACHABLE_GRACE_SECONDS
	save_state(sid, checked_at=now, ok_at=now)
	if renew:
		_renew_if_expiring(sid, session_data, token, introspection, now)
	return True


def _confirms(introspection: dict, session_data: dict) -> bool:
	if introspection.get("active") is not True:
		return False
	keycloak_sid = session_data.get("keycloak_sid")
	return not (keycloak_sid and introspection.get("sid") and introspection.get("sid") != keycloak_sid)


def _current_token(sid: str, session_data: dict) -> str | None:
	renewed = frappe.cache.get_value(_token_key(sid), expires=True, use_local_cache=False)
	return decrypt_token(renewed) or decrypt_token(session_data.get(SESSION_TOKEN_FIELD))


def _lock_key(sid: str):
	return frappe.cache.make_key(f"{LOCK_PREFIX}:{stored_sid(sid)}")


def _take_lock(sid: str) -> str | None:
	owner = secrets.token_hex(16)
	return owner if frappe.cache.set(_lock_key(sid), owner, nx=True, ex=REFRESH_LOCK_SECONDS) else None


def _release_lock(sid: str, owner: str) -> None:
	frappe.cache.eval(_UNLOCK, 1, _lock_key(sid), owner)


def _is_closed(sid: str) -> bool:
	return bool(frappe.cache.get_value(_closed_mark(stored_sid(sid)), expires=True, use_local_cache=False))


def _token_after_renewal(sid: str, session_data: dict, token: str) -> str | None:
	"""The stored token. While another request holds the renewal lock, wait for the token it brings."""
	deadline = time.monotonic() + RENEWAL_WAIT_SECONDS
	while True:
		newer = _current_token(sid, session_data)
		if newer != token:
			return newer
		if not frappe.cache.get(_lock_key(sid)):
			# The other request may have stored its token between the two reads above.
			return _current_token(sid, session_data)
		if time.monotonic() >= deadline:
			# The renewal is still running: this says nothing about the session itself.
			raise KeycloakUnreachableError("renewal is still running")
		time.sleep(0.1)


def _store_token(sid: str, token: str) -> bool:
	"""Keep the rotated token. False when the session closed meanwhile: then nothing stays written."""
	if _is_closed(sid):
		return False
	stored = encrypt_token(token)
	frappe.cache.set_value(_token_key(sid), stored, expires_in_sec=KEY_TTL)
	# The session record follows the rotation too, so a cache clear or a Redis restart keeps the new token.
	session_obj = getattr(frappe.local, "session_obj", None)
	if session_obj is not None and getattr(session_obj, "sid", None) == sid:
		frappe.local.session.data[SESSION_TOKEN_FIELD] = stored
		session_obj.update(force=True)
	if _is_closed(sid):
		# The sign-out came between the check and the writes above. Frappe also caches the session record.
		frappe.cache.delete_value(_token_key(sid))
		frappe.cache.hdel("session", stored_sid(sid))
		return False
	return True


class AccessTokenError(Exception):
	"""Keycloak no longer gives this session an access token. The person signs in again."""


def access_token(sid: str, session_data: dict) -> str:
	"""The signed-in person's own access token. Server side only: it never reaches the browser.

	Keycloak rotates the refresh token on every grant. The renewal lock lets one request ask.
	The access token is kept encrypted in Redis until shortly before it expires.
	"""
	cache_key = _access_key(sid)
	deadline = time.monotonic() + RENEWAL_WAIT_SECONDS
	while True:
		cached = decrypt_token(frappe.cache.get_value(cache_key, expires=True, use_local_cache=False))
		if cached:
			return cached
		if owner := _take_lock(sid):
			break
		if time.monotonic() >= deadline:
			raise KeycloakUnreachableError("renewal lock is busy")
		time.sleep(0.1)
	try:
		token = _current_token(sid, session_data)
		if not token:
			raise AccessTokenError("no refresh token")
		status, body = _grant(token)
		if status in (400, 401):
			raise AccessTokenError("grant refused")
		renewed, access, lifetime = (body.get(k) for k in ("refresh_token", "access_token", "expires_in"))
		if isinstance(renewed, str) and renewed and not _store_token(sid, renewed):
			raise AccessTokenError("session closed")
		if not isinstance(access, str) or not access or type(lifetime) is not int:
			raise KeycloakUnreachableError(f"status {status}")
		if lifetime > ACCESS_MARGIN_SECONDS:
			frappe.cache.set_value(
				cache_key, encrypt_token(access), expires_in_sec=lifetime - ACCESS_MARGIN_SECONDS
			)
			if _is_closed(sid):
				frappe.cache.delete_value(cache_key)
				raise AccessTokenError("session closed")
		return access
	finally:
		_release_lock(sid, owner)


def forget_access_token(sid: str) -> None:
	frappe.cache.delete_value(_access_key(sid))


def _endpoint(suffix: str) -> tuple[str, frappe._dict]:
	settings = site_settings.get()
	return helpers.realm_url(settings.internal_url, settings.realm) + suffix, settings


def introspect(token: str) -> dict:
	"""RFC 7662 introspection of the refresh token. Only the configured Keycloak is called (G-13)."""
	import requests

	try:
		url, settings = _endpoint("/protocol/openid-connect/token/introspect")
	except Exception as error:
		raise KeycloakUnreachableError("settings missing") from error
	try:
		response = requests.post(
			url,
			data={
				"token": token,
				"token_type_hint": "refresh_token",
				"client_id": settings.client_id,
				"client_secret": settings.client_secret,
			},
			headers={"Accept": "application/json"},
			timeout=REQUEST_TIMEOUT,
			allow_redirects=False,
		)
	except requests.RequestException as error:
		raise KeycloakUnreachableError("request failed") from error
	if response.status_code != 200:
		# A wrong client secret answers 401 and would end every session after the grace time. Log the status only.
		_log().warning("Keycloak introspection answered HTTP %s", response.status_code)
		raise KeycloakUnreachableError(f"status {response.status_code}")
	try:
		body = response.json()
	except ValueError as error:
		raise KeycloakUnreachableError("invalid json") from error
	if not isinstance(body, dict) or not isinstance(body.get("active"), bool):
		raise KeycloakUnreachableError("unexpected answer")
	return body


def _renew_if_expiring(sid: str, session_data: dict, token: str, introspection: dict, now: int) -> None:
	expires_at = introspection.get("exp")
	if type(expires_at) is not int or expires_at - now > REFRESH_BEFORE_EXPIRY_SECONDS:
		return
	owner = _take_lock(sid)
	if not owner:
		return
	try:
		# `access_token` may have rotated the token meanwhile. A used token must never go out again.
		if _current_token(sid, session_data) == token and (renewed := _renew(token)):
			_store_token(sid, renewed)
	finally:
		_release_lock(sid, owner)


def _grant(token: str) -> tuple[int, dict]:
	"""One refresh grant at the configured Keycloak. The answer is never logged."""
	import requests

	try:
		url, settings = _endpoint("/protocol/openid-connect/token")
		response = requests.post(
			url,
			data={
				"grant_type": "refresh_token",
				"refresh_token": token,
				"client_id": settings.client_id,
				"client_secret": settings.client_secret,
			},
			headers={"Accept": "application/json"},
			timeout=REQUEST_TIMEOUT,
			allow_redirects=False,
		)
		body = response.json() if response.status_code == 200 else {}
	except Exception as error:
		raise KeycloakUnreachableError(type(error).__name__) from error
	return response.status_code, body if isinstance(body, dict) else {}


def _renew(token: str) -> str | None:
	"""One refresh grant. A failure keeps the old token: the next introspection decides."""
	try:
		status, body = _grant(token)
	except KeycloakUnreachableError as error:
		# The renewal may have reached Keycloak. The next introspection decides about the session.
		_log().warning("Keycloak token renewal failed: %s", error)
		return None
	if status != 200:
		_log().warning("Keycloak token renewal answered HTTP %s", status)
	renewed = body.get("refresh_token")
	return renewed if isinstance(renewed, str) and renewed else None
