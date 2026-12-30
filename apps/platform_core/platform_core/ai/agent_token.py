"""Agent token: a short-lived key that the agent service uses on behalf of the user (G-148).

The token is a random value. The server stores only its SHA-256 digest. The record stays in
the cache for a limited time and is removed by itself. There is no scheduled cleanup (D-6).
"""

import hashlib
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import frappe
from frappe import _
from frappe.sessions import get_expired_threshold, get_expiry_in_seconds
from frappe.utils import now, time_diff_in_seconds

from platform_core.ai import access, store
from platform_core.ai.errors import CONTEXT
from platform_core.model_gateway.api import require_enabled
from platform_core.session_storage import stored_sid

PREFIX = "fsat_"
TTL_SECONDS = 300
MAX_CALLS = 20
MCP_PATH = "/api/method/platform_core.api.ai.mcp"
DEFAULT_AUDIENCE = "agent-service"
# Tokens sent out to a specialist service carry this audience. The MCP entry never accepts them.
SPECIALIST_AUDIENCE_PREFIX = "specialist:"


def _key(token: str, suffix: str = "") -> str:
	return "yz_agent_token:" + hashlib.sha256(token.encode()).hexdigest() + suffix


def _audience() -> str:
	return frappe.conf.get("ai_agent_audience") or DEFAULT_AUDIENCE


def issue() -> dict:
	"""Issue a new token from a human session. The token is visible only in this response."""
	access.require_human("auth", tool="issue_agent_token")
	try:
		require_enabled()
	except frappe.PermissionError:
		# The refusal is logged before the 403 leaves, since the error response rolls back.
		access.record_denial("auth", "ai_disabled", tool="issue_agent_token")
		raise
	token = PREFIX + secrets.token_urlsafe(32)
	audience = _audience()
	record = {"user": frappe.session.user, "sid": frappe.session.sid, "audience": audience}
	frappe.cache.set_value(_key(token), record, expires_in_sec=TTL_SECONDS)
	frappe.cache.set(frappe.cache.make_key(_key(token, ":calls")), MAX_CALLS, ex=TTL_SECONDS)
	access.record("auth", decision="allowed", tool="issue_agent_token")
	return {"token": token, "expires_in": TTL_SECONDS, "max_calls": MAX_CALLS, "audience": audience}


@contextmanager
def specialist_token(specialist: str) -> Iterator[str]:
	"""Issue a token for one outbound specialist call and delete it when the call ends.

	The audience names the specialist, so the MCP entry refuses the token (decision 0002).
	As in `issue`, only a human session gets one. The token of an active agent is never passed on.
	"""
	# Imported here so the inbound token check keeps its narrow dependency on the errors module.
	from platform_core.ai.errors import ToolDenied

	user, sid = frappe.session.user, getattr(frappe.session, "sid", None)
	if access.principal() != access.HUMAN or user == "Administrator" or not sid or sid == user:
		access.record_denial("auth", "identity_not_propagated", tool="issue_specialist_token")
		raise ToolDenied(
			"identity_not_propagated",
			_("A specialist must run as the signed-in user, not a shared account.", context=CONTEXT),
		)
	token = PREFIX + secrets.token_urlsafe(32)
	record = {"user": user, "sid": sid, "audience": SPECIALIST_AUDIENCE_PREFIX + specialist}
	frappe.cache.set_value(_key(token), record, expires_in_sec=TTL_SECONDS)
	access.record("auth", decision="allowed", tool="issue_specialist_token")
	try:
		yield token
	finally:
		frappe.cache.delete_value(_key(token))


def _bearer() -> str | None:
	scheme, _separator, token = (frappe.get_request_header("Authorization") or "").partition(" ")
	if scheme.lower() == "bearer" and token.startswith(PREFIX):
		return token
	return None


def _session_alive(sid: str, user: str) -> bool:
	"""Is the Frappe session that obtained the token still valid?

	The criteria are the same as in Frappe's session read (`get_session_data_from_cache` and
	`get_session_data_from_db` in `frappe/sessions.py`): idle time, the `session_end` time and
	the last use in the database. That the row exists is not enough.
	"""
	sid = stored_sid(sid)
	cached = frappe.cache.hget("session", sid)
	if cached:
		data = cached.get("data", cached)
		idle = time_diff_in_seconds(now(), data.get("last_updated"))
		if idle > get_expiry_in_seconds(data.get("session_expiry")):
			return False
		session_end = data.get("session_end")
		if session_end and datetime.now(tz=UTC) > datetime.fromisoformat(session_end):
			return False
		return cached.get("user") == user
	sessions = frappe.qb.DocType("Sessions")
	rows = (
		frappe.qb.from_(sessions)
		.select(sessions.user)
		.where(sessions.sid == sid)
		.where(sessions.lastupdate > get_expired_threshold())
		.limit(1)
		.run()
	)
	return bool(rows) and rows[0][0] == user


def authenticate_request() -> None:
	"""`auth_hooks` hook. Turns a valid token into a user only on the MCP endpoint.

	If no user is set, Frappe refuses the request with 401 (`frappe/auth.py`).
	"""
	token = _bearer()
	if not token:
		return
	record = frappe.cache.get_value(_key(token), use_local_cache=False)
	if not record:
		return
	audience = _audience()
	token_audience = record.get("audience")
	if (
		not isinstance(token_audience, str)
		or token_audience != audience
		or token_audience.startswith(SPECIALIST_AUDIENCE_PREFIX)
	):
		_log_denied(record, "wrong_audience")
		return
	# If there is a `cmd` field, Frappe ignores the path and runs that function (`frappe/app.py`).
	# So the token is not turned into an identity on a request that carries `cmd`.
	if frappe.request.path != MCP_PATH or "cmd" in frappe.form_dict or "cmd" in frappe.request.args:
		_log_denied(record, "token_out_of_scope")
		return
	if frappe.request.cookies.get("sid") not in (None, "", "Guest"):
		_log_denied(record, "cookie_with_token")
		raise frappe.PermissionError(
			_("Send either a session cookie or an agent token, not both.", context=CONTEXT)
		)
	if not store.user_enabled(record["user"]):
		_log_denied(record, "user_disabled")
		frappe.cache.delete_value(_key(token))
		return
	if not _session_alive(record["sid"], record["user"]):
		_log_denied(record, "session_ended")
		frappe.cache.delete_value(_key(token))
		return
	form_dict = frappe.local.form_dict
	frappe.set_user(record["user"])
	frappe.local.form_dict = form_dict
	frappe.local.yz_agent = {"token": token, **record}


def spend_call() -> bool:
	"""Take one call from the token's call allowance. Return false when none is left."""
	agent = getattr(frappe.local, "yz_agent", None)
	if not agent:
		return True
	return int(frappe.cache.decr(frappe.cache.make_key(_key(agent["token"], ":calls")))) >= 0


def _log_denied(record: dict, reason: str) -> None:
	"""Log a refusal of a known token. The hook runs before anything else in the request."""
	access.record_denial("auth", reason, user=record["user"], principal_type=access.AGENT)
