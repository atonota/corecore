"""Session lifetime and password rules (PROJE-KAYDI.md O-25, requirement G-43).

- The Frappe cookie session ends after 1 hour without activity, for employees and customers.
  Frappe reads the idle limit from System Settings `session_expiry` (frappe/sessions.py:523) and checks
  it on every resume, in the cache (frappe/sessions.py:373) and in the database fallback
  (frappe/sessions.py:499). `apply` writes the limit on install and on every migrate.
- The Frappe cookie session also ends 24 hours after sign-in, even with activity (G-43). The only
  lifetime Frappe checks is that idle period (frappe/sessions.py:373), so `before_request` checks the
  `creation` time Frappe stores at sign-in (frappe/sessions.py:281). A session without that time ends.
  Both limits match the Keycloak employee clients (identity/keycloak/realm/platform-realm.json).
- After the 24 hours the user authenticates again at Keycloak. Activity in another browser does not
  skip this step: the demand stays until Keycloak confirms a sign-in made during the attempt.
- The Keycloak SSO cookie lives 30 days (platform-realm.json `ssoSessionMaxLifespan`). So the 24 hours
  count from the Keycloak sign-in (`auth_time`), not only from the Frappe session. A new sign-in on
  activity alone needs an `auth_time` younger than 24 hours, and the new session keeps that `auth_time`.
- `apply` also writes the G-43 password, lock-out, reset and share-key settings into System Settings
  (docs/contracts.md section 8). The values are the weakest allowed ones: a migrate replaces a weaker
  value and keeps a stricter one (docs/decisions/0021-g43-settings-floor.md). A shorter tenant idle limit stays.
- Idle time is measured from real user activity (important finding 2 in the review). Frappe renews
  a session on every request, including background polling. `before_request` keeps its own activity
  key per session and user in Redis. Site cache clears preserve those keys. Background requests do
  not renew them.
- A user who was idle for the limit authenticates again at Keycloak. On the tenant site this holds for
  every user, employee or customer (docs/sozlesmeler.md section 3). The open Keycloak cookie must not skip
  this step: the login restarts with `prompt=login`, and the forced attempt accepts only an `auth_time`
  from that attempt. Customer durations apply only to Press.
- A cookie session belongs to the site that opened it (CC-06). Each company has its own Frappe site.
  Sign-in writes the site name and the signed-in member into the session data. `before_request` compares
  both values with the current site and the session user on every request. A session without them, or
  with another site's values, ends with 401 `SessionExpired`. So a session copied to another company's
  site, for example in a restored backup, cannot read that site's records.
- A cookie session also needs the membership of the site's company (CC-10, `site_membership`). Sign-in
  writes the active membership record into the session data. `before_request` checks the membership
  again on every request. A session of a member whose membership ended or was deleted ends with 401
  `SessionExpired`. Memberships of other companies, and their sites, stay open.
- A company may limit its site to its own networks (CC-205, `network_policy`). `before_request` checks the
  client address that the server reports on every request of a signed-in user. A request from another
  network gets 403 `PermissionError`. A forged forwarding header cannot change the address.
- The permission cache of a session follows role changes (CC-200). Sign-in reads the membership version
  of the member together with the member's roles and writes both into the session data. A saved role
  change gives the member a new version (`site_membership.roles_changed`). `before_request` compares the
  two versions on every request. On an older version it clears the cached roles and permissions of the
  member, reads the roles again and stores the new version. The session stays open. So a member whose
  role went down to read keeps reading, and an old write permission no longer allows an update.
"""

import re
import time

import frappe
from frappe.utils import cint, cstr, now_datetime, time_diff_in_seconds

from platform_core.identity import company_status, network_policy, site_membership
from platform_core.identity.sign_in_turn import take_sign_in_turn
from platform_core.session_storage import stored_sid
from platform_core.shell.api import forget_user_bootstrap
from platform_core.site_guard import bind_current_session, verify_current_request

# System Settings validates hh:mm. Frappe's session parser expects hh:mm:ss.
SYSTEM_SETTINGS_IDLE_TIMEOUT = "01:00"
IDLE_TIMEOUT = f"{SYSTEM_SETTINGS_IDLE_TIMEOUT}:00"
IDLE_SECONDS = 3600
SESSION_EXPIRY_PATTERN = re.compile(r"[0-9]{1,3}:[0-9]{2}")
MAX_LIFESPAN_SECONDS = 86400
# G-43: every System Settings value written on install and migrate.
SYSTEM_SETTINGS = {
	"session_expiry": SYSTEM_SETTINGS_IDLE_TIMEOUT,
	"enable_password_policy": 1,
	"minimum_password_score": "3",
	"allow_consecutive_login_attempts": 5,
	"allow_login_after_fail": 300,
	"logout_on_password_reset": 1,
	"reset_password_link_expiry_duration": 900,
	"password_reset_limit": 3,
	"document_share_key_expiry": 7,
}
# docs/decisions/0021-g43-settings-floor.md: a stricter value chosen by an administrator stays.
# For these fields a higher number is stricter.
AT_LEAST_FIELDS = frozenset({"minimum_password_score", "allow_login_after_fail"})
# For these fields a lower number is stricter. Zero switches the limit off, so zero is replaced.
AT_MOST_FIELDS = frozenset(
	{
		"allow_consecutive_login_attempts",
		"reset_password_link_expiry_duration",
		"password_reset_limit",
		"document_share_key_expiry",
	}
)
ACTIVITY_PREFIX = "kimlik_activity"
# CC-06: session data fields that tie a cookie session to one site and one member of that site.
SITE_FIELD = "platform_site"
MEMBER_FIELD = "platform_member"
SITE_MISMATCH = "Session of another site"
MEMBERSHIP_ENDED = "Company membership ended"
# CC-200: session data field with the membership version and the roles read together with it.
ACCESS_FIELD = "platform_access"
COMPANY_NOT_ACTIVE = "Company is suspended or closed"
# Session data field with the Keycloak `auth_time` of the sign-in that opened the session.
AUTH_TIME_FIELD = "keycloak_auth_time"
AUTH_TIME_LEEWAY = 30
BACKGROUND_HEADER = "X-Platform-Background"
METHOD_PATH = re.compile(r"^/api/(?:v[12]/)?method/([^/?#]+)")
# Polling and realtime helpers of the desk. They keep a tab alive but are not user activity.
BACKGROUND_METHOD_PREFIXES = (
	"frappe.realtime.",
	"frappe.desk.notifications.",
	"frappe.auth.get_logged_user",
	"frappe.sessions.get",
)


def parse_idle_seconds(raw_timeout: object) -> int | None:
	"""Parse an ASCII hh:mm timeout within the O-25 ceiling (1..60 minutes) into seconds."""
	if not isinstance(raw_timeout, str) or not SESSION_EXPIRY_PATTERN.fullmatch(raw_timeout):
		return None
	hours_str, minutes_str = raw_timeout.split(":")
	hours, minutes = int(hours_str), int(minutes_str)
	total_seconds = (hours * 60 + minutes) * 60
	if minutes >= 60 or total_seconds < 60 or total_seconds > IDLE_SECONDS:
		return None
	return total_seconds


def effective_idle_seconds() -> int:
	"""Return the tenant's configured idle limit capped at the O-25 ceiling (3600 seconds)."""
	configured = frappe.db.get_single_value("System Settings", "session_expiry")
	return parse_idle_seconds(configured) or IDLE_SECONDS


def effective_idle_timeout() -> str:
	"""Format the effective idle limit as hh:mm:ss for session records."""
	total_minutes = effective_idle_seconds() // 60
	hours, minutes = divmod(total_minutes, 60)
	return f"{hours:02d}:{minutes:02d}:00"


def _needs_write(field: str, current, wanted) -> bool:
	"""True when the stored value is weaker than G-43, or differs where the value must be exact."""
	if field == "session_expiry":
		# G-97: a tenant may choose a shorter idle limit. Only a value outside 1..60 minutes is replaced.
		return parse_idle_seconds(current) is None
	if field in AT_LEAST_FIELDS:
		return cint(current) < cint(wanted)
	if field in AT_MOST_FIELDS:
		return not 0 < cint(current) <= wanted
	if isinstance(wanted, int):
		return cint(current) != wanted
	return cstr(current) != wanted


def apply() -> None:
	"""Writes the G-43 settings into System Settings. Called by `after_install` and `after_migrate`.

	Only weaker values are replaced, so a second run changes nothing and a stricter value stays.
	The two switches are exact. A shorter idle limit chosen by the tenant stays.
	"""
	changes = {
		field: wanted
		for field, wanted in SYSTEM_SETTINGS.items()
		if _needs_write(field, frappe.db.get_single_value("System Settings", field), wanted)
	}
	if changes:
		# V-1 exception: plain fields of a single DocType, no validation side effects are wanted here.
		frappe.db.set_single_value("System Settings", changes)
		frappe.clear_cache()


def _session_key(sid: str) -> str:
	return f"{ACTIVITY_PREFIX}:sid:{stored_sid(sid)}"


def _user_key(user: str) -> str:
	return f"{ACTIVITY_PREFIX}:user:{user}"


def mark_activity(sid: str | None, user: str) -> None:
	"""Records real user activity. Each key lives for the idle limit and is renewed by real requests."""
	limit = effective_idle_seconds()
	if sid and sid != "Guest":
		frappe.cache.set_value(_session_key(sid), int(time.time()), expires_in_sec=limit)
	frappe.cache.set_value(_user_key(user), int(time.time()), expires_in_sec=limit)


def forget_session(
	sid: str | None, user: str | None, *, forget_bootstrap: bool = True, stored: bool = False
) -> None:
	"""Deletes the server-side data a closed session leaves behind (O-73).

	Removes the activity key of the session, the keys of a support or impersonation session (CW-P42) and
	the shell bootstrap cache of the user. The user activity
	key stays: other sessions of the same user read it. Every sign-out path calls this function.

	A caller that closes several sessions of one user passes `forget_bootstrap=False` and calls
	`forget_user_cache` once per user afterwards. The bootstrap cleanup searches the shared Redis, so it
	must not repeat for every session (AJA-3292).

	A cache failure is logged, not raised. Sign-out must still close the session, and the keys expire on
	their own: the activity key after the idle limit, the bootstrap cache after 60 seconds.
	"""
	# Each delete has its own guard: a failing first delete still lets the second one run.
	if sid and sid != "Guest":
		try:
			frappe.cache.delete_value(f"{ACTIVITY_PREFIX}:sid:{sid}" if stored else _session_key(sid))
		except Exception:
			frappe.log_error(title=frappe._("Session activity key cleanup failed", context="platform_core.identity"))
		try:
			from platform_core.identity import impersonation

			impersonation.FrappeImpersonationSessionGateway().forget_closed_session(sid)
		except Exception:
			frappe.log_error(title=frappe._("Support session key cleanup failed", context="platform_core.identity"))
	if forget_bootstrap:
		forget_user_cache(user)


def forget_user_cache(user: str | None) -> None:
	"""Deletes the shell bootstrap cache of the user. A cache failure is logged, not raised."""
	if user and user != "Guest":
		try:
			forget_user_bootstrap(user)
		except Exception:
			frappe.log_error(
				title=frappe._("Session bootstrap cache cleanup failed", context="platform_core.identity")
			)


def _fresh_sign_in_key(user: str) -> str:
	return f"{ACTIVITY_PREFIX}:fresh_sign_in:{user}"


def recently_active(user: str) -> bool:
	return frappe.cache.get_value(_user_key(user), expires=True, use_local_cache=False) is not None


def _demand_fresh_sign_in(user: str) -> None:
	"""The next sign-in of the user must authenticate at Keycloak again (G-43).

	The demand lives 24 hours. After that the `auth_time` of the old Keycloak sign-in is older than
	24 hours, and `check_fresh_authentication` asks for a new sign-in on that ground alone.
	"""
	frappe.cache.set_value(_fresh_sign_in_key(user), int(time.time()), expires_in_sec=MAX_LIFESPAN_SECONDS)


def _fresh_sign_in_demanded(user: str) -> bool:
	return frappe.cache.get_value(_fresh_sign_in_key(user), expires=True, use_local_cache=False) is not None


def site_binding(user: str) -> dict:
	"""Session data that ties a new session to this site and to its signed-in member (CC-06).

	On a site with a company it also names the member's active membership record (CC-10).
	"""
	return {
		SITE_FIELD: frappe.local.site,
		MEMBER_FIELD: user,
		**site_membership.session_values(user),
		ACCESS_FIELD: access_snapshot(user),
	}


def access_snapshot(user: str) -> dict:
	"""The membership version of `user` and the roles read with it (CC-200).

	The version is read before the roles. A role change that lands between the two reads gives a newer
	version, so the next request computes the roles again.
	"""
	version = site_membership.membership_version(user)
	return {"version": version, "roles": sorted(frappe.get_roles(user))}


def access_current(session_data, user: str) -> bool:
	"""True when the session data holds the current membership version of `user` (CC-200)."""
	stored = (session_data or {}).get(ACCESS_FIELD)
	version = stored.get("version") if isinstance(stored, dict) else None
	return bool(version) and version == site_membership.membership_version(user)


def refresh_access(sid: str, user: str, session) -> bool:
	"""Computes the permissions of a session with an older membership version again (CC-200).

	Clears the cached roles and permissions of the member, reads the roles with the current version
	and stores both in the session record. Returns True when the session was refreshed.
	"""
	session_data = session.get("data")
	if access_current(session_data, user):
		return False
	frappe.clear_cache(user=user)
	snapshot = access_snapshot(user)
	if session_data is None:
		session_data = session["data"] = frappe._dict()
	session_data[ACCESS_FIELD] = snapshot
	session_obj = getattr(frappe.local, "session_obj", None)
	if session_obj is not None and getattr(session_obj, "sid", None) == sid:
		session_obj.update(force=True)
	return True


def bound_to_site(session_data, user: str | None) -> bool:
	"""True when the session data names the current site and the session user as its member (CC-06)."""
	site = getattr(frappe.local, "site", None)
	values = session_data or {}
	return bool(site and user) and values.get(SITE_FIELD) == site and values.get(MEMBER_FIELD) == user


def session_member() -> dict:
	"""The site and the member of the current cookie session (CC-06).

	The values come only from a session bound to this site. Any other session gets 401 `SessionExpired`.
	`issuer` and `subject` name the verified identity of a Keycloak sign-in. Other sign-ins leave them empty.
	"""
	session = getattr(frappe.local, "session", None) or {}
	session_data = session.get("data") or {}
	user = session.get("user")
	if not user or user == "Guest" or not bound_to_site(session_data, user):
		raise frappe.SessionExpired
	return {
		"site": session_data[SITE_FIELD],
		"user": session_data[MEMBER_FIELD],
		"issuer": session_data.get("keycloak_iss"),
		"subject": session_data.get("keycloak_sub"),
	}


def on_session_creation(login_manager=None) -> None:
	"""`on_session_creation` hook (frappe/auth.py:247): binds the new session to this site.

	Frappe stores the session record before this hook runs (frappe/sessions.py:345). So the hook writes
	the binding into the stored record at once. A new session also counts as activity.
	"""
	session = getattr(frappe.local, "session", None)
	user = session.get("user") if session else None
	if user and user != "Guest":
		session.data.update(site_binding(user))
		# The Keycloak sign-in writes its own session values and stores the record itself (sign_in.py).
		session_obj = getattr(frappe.local, "session_obj", None)
		if session_obj is not None and not frappe.flags.identity_sign_in_pending:
			# Frappe has committed the session, and `site_binding` has read the database since then.
			take_sign_in_turn(user)
			session_obj.update(force=True)
	bind_current_session()
	if not frappe.flags.identity_sign_in_pending:
		mark_activity(frappe.session.sid, frappe.session.user)


def on_logout(login_manager=None) -> None:
	"""Clean up the current cookie session before Frappe switches it to Guest."""
	# LoginManager also fires this hook when an admin signs out another user. The hook
	# receives no target user, so only handle Frappe's native logout methods here.
	request = getattr(frappe.local, "request", None)
	if request is None:
		return

	# Frappe dispatches cmd before looking at the API path.
	method = frappe.form_dict.get("cmd")
	if not method:
		match = METHOD_PATH.match(request.path or "")
		method = match[1] if match else None
	if method in ("logout", "web_logout", "frappe.handler.logout", "frappe.handler.web_logout"):
		from platform_core.identity import keycloak_session

		try:
			# Also stops a token request that is still in flight. It would bring the session back.
			keycloak_session.forget(frappe.session.sid)
		except Exception:
			# Sign-out must still close the session. The keys expire on their own.
			frappe.log_error(title=frappe._("Session token cleanup failed", context="platform_core.identity"))
		forget_session(frappe.session.sid, frappe.session.user)


def is_background_request(request) -> bool:
	"""Requests that must not renew the idle time (O-25: background sync does not extend sessions)."""
	if request.headers.get(BACKGROUND_HEADER) == "1":
		return True
	return requested_method(request).startswith(BACKGROUND_METHOD_PREFIXES)


def requested_method(request) -> str:
	"""Method name of a request in every form Frappe accepts (important finding 2 in the merge review).

	`/api/method/<m>`, `/api/v1/method/<m>`, `/api/v2/method/<m>` and the `cmd` field in the form, the
	query string or a JSON body.
	"""
	path = request.path or ""
	match = METHOD_PATH.match(path)
	if match:
		return match.group(1)
	# Frappe reads `cmd` from the form, the query string and a JSON body into `form_dict`
	# (frappe/app.py:338). Reading `form_dict` covers all three (important finding 2 in merge review 2).
	return str(frappe.form_dict.get("cmd") or request.form.get("cmd") or request.args.get("cmd") or "")


def _idle_limit_reached(sid: str) -> bool:
	limit = effective_idle_seconds()
	last_activity = frappe.cache.get_value(_session_key(sid), expires=True, use_local_cache=False)
	if last_activity is not None:
		return time.time() - last_activity >= limit

	# An expired or missing key may belong to a session from before this hook ran.
	# Creation is a safe baseline: Frappe updates last_updated even on background requests.
	created_at = frappe.session.data.get("creation")
	return not created_at or time_diff_in_seconds(now_datetime(), created_at) >= limit


def _valid_auth_time(auth_time) -> bool:
	return type(auth_time) in (int, float)


def _lifespan_reached() -> bool:
	"""True 24 hours after sign-in (G-43). Activity does not extend the total lifespan.

	The age counts from the Keycloak sign-in when the session stores it, because a new Frappe session
	can rest on an older Keycloak sign-in. A session without a creation time counts as too old.
	"""
	created_at = frappe.session.data.get("creation")
	if not created_at or time_diff_in_seconds(now_datetime(), created_at) >= MAX_LIFESPAN_SECONDS:
		return True
	auth_time = frappe.session.data.get(AUTH_TIME_FIELD)
	return _valid_auth_time(auth_time) and time.time() - auth_time >= MAX_LIFESPAN_SECONDS


def before_request() -> None:
	"""Ends a cookie session that is older than 24 hours or idle for the idle limit.

	Frappe renews `last_updated` on every request, background polling included (frappe/sessions.py:420).
	This hook measures real activity instead. A request with the session cookie is always checked.
	"""
	request = getattr(frappe.local, "request", None)
	session = getattr(frappe.local, "session", None)
	if request is None or session is None:
		return
	verify_current_request(after_auth=False)
	sid, user = session.get("sid"), session.get("user")
	# CC-205: a signed-in user reaches the site only from the company's networks, token identities too.
	network_policy.enforce(request, user)
	# Important finding 1 in the merge review: check cookie sessions even with an Authorization header.
	# Token identities (service and mobile) carry no session record: their sid is "Guest", or the user
	# name for Frappe API keys (frappe/auth.py validate_auth_via_api_keys).
	if not sid or sid == "Guest" or not user or user == "Guest" or sid == user:
		return
	# CC-06: a session opened on another company's site ends before it can touch this site.
	if not bound_to_site(session.get("data"), user):
		end_session(sid, user, SITE_MISMATCH)
	# CC-75: only an active company lets its members in. A suspended or closed company keeps them out.
	company_open = company_status.service().access_open(frappe.local.site)
	if user not in site_membership.EXEMPT_USERS and not company_open:
		end_session(sid, user, COMPANY_NOT_ACTIVE)
	# CC-10: the membership of this site's company is read again on every request.
	if site_membership.membership_ended(user, session.get("data")):
		end_session(sid, user, MEMBERSHIP_ENDED)
	# G-163 review: Frappe also takes the session id from the `sid` form field (frappe/sessions.py:228).
	# Such a request is checked like a cookie request.
	if _lifespan_reached():
		end_session(sid, user, "Session lifetime")
	if _idle_limit_reached(sid):
		end_session(sid, user, "Idle timeout")
	# G-163 item 3: background requests are checked too. A closed Keycloak session must not stay open here.
	from platform_core.identity import keycloak_session

	background = is_background_request(request)
	if not keycloak_session.ensure_active(sid, session.get("data") or {}, renew=not background):
		end_session(sid, user, "Keycloak session ended")
	# CC-200: an older membership version means the cached roles and permissions are void.
	# Background requests read records too, so they are refreshed as well.
	refresh_access(sid, user, session)
	if not background:
		mark_activity(sid, user)


def refuse_token_of_inactive_company() -> None:
	"""CC-P762 (`auth_hooks`): a token of a suspended or closed company is refused like a session.

	`before_request` runs before the token hooks name the user, so it sees only cookie sessions. This
	hook runs after them: ServiceKey, mobile, agent, OAuth and Frappe API key identities stay out.
	The identity-sync service token acts as Administrator. It stays exempt, so it can reopen the
	company. A cookie session is left to `before_request`, which ends it.
	"""
	session = getattr(frappe.local, "session", None)
	if getattr(frappe.local, "request", None) is None or session is None:
		return
	sid, user = session.get("sid"), session.get("user")
	if not user or user in site_membership.EXEMPT_USERS or sid not in (None, "", "Guest", user):
		return
	if not company_status.service().access_open(frappe.local.site):
		frappe.set_user("Guest")
		frappe.throw(
			frappe._("The company is suspended or closed.", context="platform_core.identity"),
			frappe.AuthenticationError,
		)


def end_session(sid: str, user: str, reason: str) -> None:
	"""Closes the cookie session and answers 401 `SessionExpired` (SZ-8)."""
	from frappe.auth import clear_cookies
	from frappe.sessions import delete_session

	from platform_core.identity import keycloak_session

	delete_session(sid, user=user, reason=reason)
	if reason == "Session lifetime":
		_demand_fresh_sign_in(user)
	forget_session(sid, user)
	keycloak_session.forget(sid)
	clear_cookies()
	frappe.local.session = frappe._dict({"user": "Guest", "sid": "Guest", "data": frappe._dict()})
	frappe.set_user("Guest")
	raise frappe.SessionExpired


def check_fresh_authentication(user: str, claims: dict, record: dict) -> str:
	"""Decides how a sign-in continues (O-25, important finding 2 in the review, contract section 3).

	Every user of the tenant site gets the employee durations. Returns "ok", "force" (restart with
	`prompt=login`) or "refuse". A user who had real activity in
	the last hour continues. Otherwise Keycloak must confirm a sign-in made during this very attempt:
	`auth_time` must not be older than the start of the forced attempt. A user whose session reached
	24 hours, or whose Keycloak sign-in is older than 24 hours, does not continue on activity alone (G-43).
	"""
	# Keycloak confirmed a sign-in made during this attempt: that is a fresh authentication.
	if fresh_for_attempt(claims, record):
		frappe.cache.delete_value(_fresh_sign_in_key(user))
		return "ok"
	# docs/sozlesmeler.md section 3: on the tenant site every user gets the employee durations.
	# Review 3 finding 1: activity does not renew a Keycloak sign-in older than 24 hours.
	if recently_active(user) and not _fresh_sign_in_demanded(user) and _within_lifespan(claims):
		return "ok"
	return "refuse" if record.get("force_login") else "force"


def _within_lifespan(claims: dict) -> bool:
	"""True when Keycloak's `auth_time` is younger than 24 hours. A missing `auth_time` is too old."""
	auth_time = claims.get("auth_time")
	return _valid_auth_time(auth_time) and time.time() - auth_time < MAX_LIFESPAN_SECONDS


def session_auth_time(claims: dict) -> dict:
	"""Session data that lets the 24 hour limit count from the Keycloak sign-in."""
	auth_time = claims.get("auth_time")
	return {AUTH_TIME_FIELD: int(auth_time)} if _valid_auth_time(auth_time) else {}


def fresh_for_attempt(claims: dict, record: dict) -> bool:
	"""Keycloak's `auth_time` is not older than the start of this sign-in attempt (with a small leeway)."""
	auth_time = claims.get("auth_time")
	started = record.get("started_at")
	if type(auth_time) not in (int, float) or type(started) is not int:
		return False
	return auth_time >= started - AUTH_TIME_LEEWAY
