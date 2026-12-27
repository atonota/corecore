# SPDX-License-Identifier: MIT
"""Tenant support session bound to single-scope customer consent on Press (G-18, O-65, SA-27, SA-42, CC-P229, CC-P230).

- Four support scopes exist: `view`, `follow`, `control` and `impersonate`. Each scope requires its
  own separate Press customer consent record and its own bounded duration. `control` and
  `impersonate` remain closed and are refused on the server with HTTP 403.
- `start` exchanges a single-use Press ticket for a session of one limited local user, verifies the
  active scope (`view` or `follow`) and persists an immutable `PLT Support Session` audit record
  with the consent version, the operator's verified Keycloak `iss` and `sub`, the operator's
  Keycloak session ID, the approved scope and record targets, and the start and expiry times.
- `check_request` asks Press on every request of that user whether the consent and its exact scope
  still hold, then verifies the HTTP method and route against that single scope:
  - `view` allows only read-only `GET /api/resource/<DocType>/<RecordName>` on approved targets.
  - `follow` allows only read-only activity tracking (`GET /api/v2/document/<DocType>/<RecordName>/activity`
    or `GET /api/method/frappe.desk.form.load.get_docinfo` on approved targets) without screen
    sharing or live/realtime sockets.
  - Write operations, administrative DocTypes, tokens, API keys and realtime sockets are refused.
- Expiry, revocation, a scope mismatch, a transferred site, a lost support role or an unreachable
  Press stamps `ended_at` on `PLT Support Session` and terminates the session.
- `view` and `follow` never escalate to administrator access: the support user must not be
  `Administrator` and must not hold `Administrator`, `System Manager` or `Tenant Admin`.
"""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
import http.client
import json
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import frappe
from frappe import _

from platform_core.identity.support_access import RESTRICTED_DOCTYPES
from platform_core.shell.request_header import outbound_headers

SUPPORT_SESSION_DOCTYPE = "PLT Support Session"
PRESS_URL_KEY = "support_press_url"
SUPPORT_USER_KEY = "support_session_user"
CACHE_PREFIX = "plt_support_session:sid:"
DEADLINE_PREFIX = "plt_support_deadline:sid:"
RECORD_PREFIX = "plt_support_record:sid:"
HISTORY_WINDOW = 86400
REDEEM_METHOD = "press_tr.api.support.redeem_tenant_session"
CHECK_METHOD = "press_tr.api.support.check_tenant_session"
DOCINFO_METHOD = "frappe.desk.form.load.get_docinfo"
DOCINFO_PATH = f"/api/method/{DOCINFO_METHOD}"
ADMINISTRATOR_ROLES = frozenset({"Administrator", "System Manager", "Tenant Admin"})
TIMEOUT_SECONDS = 3
MAX_RESPONSE_BYTES = 16 * 1024
MAX_SECRET_LENGTH = 128
MAX_CLAIM_LENGTH = 255

SCOPE_VIEW = "view"
SCOPE_FOLLOW = "follow"
SCOPE_CONTROL = "control"
SCOPE_IMPERSONATE = "impersonate"
SUPPORT_SCOPES = (SCOPE_VIEW, SCOPE_FOLLOW, SCOPE_CONTROL, SCOPE_IMPERSONATE)
ENABLED_SUPPORT_SCOPES = (SCOPE_VIEW, SCOPE_FOLLOW)
CLOSED_SUPPORT_SCOPES = (SCOPE_CONTROL, SCOPE_IMPERSONATE)

_pending_session_doc: ContextVar[Any] = ContextVar("pending_support_session_doc", default=None)


def may_open_support_session(document: Any) -> bool:
	"""True only while `FrappeSupportSessionStore` is inserting the active new session row."""
	is_new_fn = getattr(document, "is_new", None)
	is_new_record = bool(is_new_fn()) if callable(is_new_fn) else True
	return _pending_session_doc.get() is document and is_new_record


class _ConsentRevokedError(Exception):
	"""Press explicitly revoked the consent bound to this session."""


class _NoRedirect(HTTPRedirectHandler):
	def redirect_request(self, req, fp, code, msg, headers, newurl):
		# The request carries a site-bound secret for the configured host only.
		return None


_OPENER = build_opener(_NoRedirect())


@dataclass(frozen=True, slots=True)
class SupportSessionOpening:
	"""Immutable specification of a newly opened tenant support session."""

	consent: str
	consent_version: int
	operator_issuer: str
	operator_subject: str
	keycloak_session_id: str
	scope: str
	started_at: datetime
	expires_at: datetime
	access_scope: str = SCOPE_VIEW


def deny() -> None:
	frappe.throw(
		_("The support session is not authorized.", context="platform_core.identity"), frappe.PermissionError
	)


def _press_url() -> str:
	base = frappe.conf.get(PRESS_URL_KEY)
	if not isinstance(base, str) or any(ord(char) <= 32 or ord(char) == 127 for char in base):
		deny()
	address = urlsplit(base)
	if (
		address.scheme != "https"
		or not address.hostname
		or address.username is not None
		or address.password is not None
		or address.query
		or address.fragment
	):
		deny()
	return base.rstrip("/")


def _call_press(method: str, payload: dict) -> dict:
	"""POST to Press. Any failure, including an unreachable Press, is a refusal."""
	request = Request(
		f"{_press_url()}/api/method/{method}",
		data=json.dumps(payload).encode(),
		headers={"Content-Type": "application/json", "Accept": "application/json", **outbound_headers()},
		method="POST",
	)
	try:
		with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
			if response.status != 200:
				deny()
			body = response.read(MAX_RESPONSE_BYTES + 1)
	except HTTPError as exc:
		is_revoked = (
			method == CHECK_METHOD
			and exc.code == 403
			and bool(exc.headers)
			and exc.headers.get("X-Support-Consent") == "revoked"
		)
		exc.close()
		if is_revoked:
			raise _ConsentRevokedError from exc
		deny()
	except (URLError, TimeoutError, OSError, http.client.HTTPException):
		deny()
	if len(body) > MAX_RESPONSE_BYTES:
		deny()
	try:
		message = json.loads(body).get("message")
	except (ValueError, AttributeError):
		deny()
	if not isinstance(message, dict):
		deny()
	return message


def _support_user() -> str:
	user = frappe.conf.get(SUPPORT_USER_KEY)
	if not isinstance(user, str) or not user or user in {"Administrator", "Guest"}:
		deny()
	if not frappe.db.get_value("User", user, "enabled"):
		deny()
	if ADMINISTRATOR_ROLES.intersection(frappe.get_roles(user)):
		deny()
	return user


def _seconds(reply: dict) -> int:
	expires_in = reply.get("expires_in")
	if type(expires_in) is not int or expires_in <= 0:
		deny()
	return expires_in


def _consent(reply: dict) -> str:
	consent = reply.get("consent")
	if not isinstance(consent, str) or not consent.strip() or len(consent) > 140:
		deny()
	return consent


def _consent_version(reply: dict) -> int:
	version = reply.get("consent_version")
	if type(version) is not int or version < 1:
		deny()
	return version


def _support_scope(reply: dict) -> str:
	if "scope" not in reply:
		return SCOPE_VIEW
	raw_scope = reply.get("scope")
	if not isinstance(raw_scope, str) or raw_scope not in ENABLED_SUPPORT_SCOPES:
		deny()
	return str(raw_scope)


def _identity_claim(reply: dict, field_name: str) -> str:
	raw_claim = reply.get(field_name)
	if not isinstance(raw_claim, str):
		deny()
	cleaned = raw_claim.strip()
	if (
		not cleaned
		or len(cleaned) > MAX_CLAIM_LENGTH
		or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
	):
		deny()
	return cleaned


def _validated_target(target: object, *, access_scope: str | None = None) -> tuple[str, str]:
	if not isinstance(target, dict):
		deny()
	if "scope" in target:
		target_scope = target.get("scope")
		if (
			not isinstance(target_scope, str)
			or target_scope not in ENABLED_SUPPORT_SCOPES
			or (access_scope is not None and target_scope != access_scope)
		):
			deny()
	doctype = target.get("doctype")
	record_name = target.get("name") if "name" in target else target.get("record_name")
	if any(
		not isinstance(part, str)
		or not part
		or "/" in part
		or part in {".", ".."}
		or any(ord(ch) < 32 or ord(ch) == 127 for ch in part)
		for part in (doctype, record_name)
	):
		deny()
	if str(doctype) in RESTRICTED_DOCTYPES:
		deny()
	return str(doctype), str(record_name)


def _approved_targets(consent: str, *, access_scope: str | None = None) -> tuple[tuple[str, str], ...]:
	records = frappe.conf.get("support_session_records")
	configured = records.get(consent) if isinstance(records, dict) else None
	if isinstance(configured, dict):
		return (_validated_target(configured, access_scope=access_scope),)
	if isinstance(configured, list | tuple) and 0 < len(configured) <= 20:
		parsed: list[tuple[str, str]] = []
		for entry in configured:
			candidate = _validated_target(entry, access_scope=access_scope)
			if candidate not in parsed:
				parsed.append(candidate)
		return tuple(parsed)
	deny()
	return ()


def _format_scope(targets: tuple[tuple[str, str], ...], access_scope: str = SCOPE_VIEW) -> str:
	target_lines = [f"{doctype}/{record_name}" for doctype, record_name in targets]
	if access_scope == SCOPE_VIEW:
		return "\n".join(target_lines)
	return "\n".join([access_scope, *target_lines])


def _moment_from_epoch(epoch_seconds: float) -> datetime:
	utils_mod = getattr(frappe, "utils", None)
	now_fn = getattr(utils_mod, "now_datetime", None)
	if callable(now_fn):
		current = now_fn()
		if isinstance(current, datetime):
			delta = epoch_seconds - time.time()
			if abs(delta) < 0.001:
				return current
			return current + timedelta(seconds=delta)
	return datetime.fromtimestamp(epoch_seconds)


class TenantSupportScopeGuard:
	"""Enforces the active single support scope (`view` or `follow`) on every tenant HTTP request."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def verify_opening(self, *, consent: str, access_scope: str) -> tuple[tuple[str, str], ...]:
		if not isinstance(access_scope, str) or access_scope not in ENABLED_SUPPORT_SCOPES:
			deny()
		return _approved_targets(consent, access_scope=access_scope)

	def verify_request(self, *, consent: str, access_scope: str) -> None:
		if not isinstance(access_scope, str) or access_scope not in ENABLED_SUPPORT_SCOPES:
			deny()
		targets = _approved_targets(consent, access_scope=access_scope)
		active = self._active_runtime()
		request = getattr(getattr(active, "local", None), "request", None)
		if not request or getattr(request, "method", None) != "GET":
			deny()
		request_path = getattr(request, "path", None)
		if not isinstance(request_path, str) or not request_path:
			deny()
		form_fields = getattr(active, "form_dict", None)

		if access_scope == SCOPE_VIEW:
			allowed_view_paths = {
				f"/api/resource/{doctype}/{record_name}" for doctype, record_name in targets
			}
			# Query parameters and RPC commands must not redirect the read to another operation.
			if request_path not in allowed_view_paths or form_fields:
				deny()
			return

		if access_scope == SCOPE_FOLLOW:
			allowed_activity_paths = {
				f"/api/v2/document/{doctype}/{record_name}/activity"
				for doctype, record_name in targets
			}
			if request_path in allowed_activity_paths and not form_fields:
				return
			if request_path == DOCINFO_PATH and isinstance(form_fields, dict):
				extra_keys = set(form_fields) - {"doctype", "name", "cmd"}
				cmd_entry = form_fields.get("cmd")
				target_pair = (form_fields.get("doctype"), form_fields.get("name"))
				if (
					not extra_keys
					and (cmd_entry is None or cmd_entry == DOCINFO_METHOD)
					and target_pair in targets
				):
					return
			deny()
			return

		deny()


class FrappeSupportSessionStore:
	"""Persistence adapter writing immutable `PLT Support Session` records and their end time."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def record_start(self, opening: SupportSessionOpening) -> str:
		active = self._active_runtime()
		get_doc_fn = getattr(active, "get_doc", None)
		if not callable(get_doc_fn):
			deny()
		document = get_doc_fn(
			{
				"doctype": SUPPORT_SESSION_DOCTYPE,
				"consent": opening.consent,
				"consent_version": opening.consent_version,
				"operator_issuer": opening.operator_issuer,
				"operator_subject": opening.operator_subject,
				"keycloak_session_id": opening.keycloak_session_id,
				"scope": opening.scope,
				"started_at": opening.started_at,
				"expires_at": opening.expires_at,
				"ended_at": None,
			}
		)
		context_token = _pending_session_doc.set(document)
		try:
			insert_fn = getattr(document, "insert", None)
			if callable(insert_fn):
				insert_fn()
			else:
				document.db_insert()
		finally:
			_pending_session_doc.reset(context_token)
		record_name = getattr(document, "name", None)
		if not isinstance(record_name, str) or not record_name.strip():
			deny()
		return record_name

	def record_end(self, record_name: str | None, ended_at: datetime) -> None:
		if not isinstance(record_name, str) or not record_name.strip():
			return
		active = self._active_runtime()
		database = getattr(active, "db", None)
		set_value_fn = getattr(database, "set_value", None)
		if not callable(set_value_fn):
			return
		exists_fn = getattr(database, "exists", None)
		if callable(exists_fn) and not exists_fn(SUPPORT_SESSION_DOCTYPE, record_name):
			return
		get_value_fn = getattr(database, "get_value", None)
		if callable(get_value_fn):
			existing_end = get_value_fn(SUPPORT_SESSION_DOCTYPE, record_name, "ended_at")
			if existing_end not in (None, ""):
				return
		set_value_fn(
			SUPPORT_SESSION_DOCTYPE,
			record_name,
			"ended_at",
			ended_at,
			update_modified=False,
		)
		commit_fn = getattr(database, "commit", None)
		if callable(commit_fn):
			commit_fn()


class SupportSessionService:
	"""Coordinates Press-consented tenant support sessions, scope checks and immutable audit rows."""

	def __init__(
		self,
		*,
		press_caller: Callable[[str, dict], dict] | None = None,
		session_store: FrappeSupportSessionStore | None = None,
		scope_guard: TenantSupportScopeGuard | None = None,
		clock: Callable[[], float] | None = None,
		moment_clock: Callable[[float], datetime] | None = None,
	) -> None:
		self._press_caller = _call_press if press_caller is None else press_caller
		self._session_store = FrappeSupportSessionStore() if session_store is None else session_store
		self._scope_guard = TenantSupportScopeGuard() if scope_guard is None else scope_guard
		self._clock = (lambda: time.time()) if clock is None else clock
		self._moment_clock = _moment_from_epoch if moment_clock is None else moment_clock

	def start(self, ticket: str) -> dict:
		"""Open a single-scope support session from a Press ticket and persist its audit record."""
		if frappe.session.user not in ("", "Guest"):
			deny()
		user = _support_user()
		if not isinstance(ticket, str) or not 0 < len(ticket) <= MAX_SECRET_LENGTH:
			deny()
		requested_at = self._clock()
		reply = self._press_caller(REDEEM_METHOD, {"ticket": ticket, "site": frappe.local.site})
		if reply.get("site") != frappe.local.site:
			deny()
		consent = _consent(reply)
		consent_version = _consent_version(reply)
		access_scope = _support_scope(reply)
		operator_issuer = _identity_claim(reply, "operator_issuer")
		operator_subject = _identity_claim(reply, "operator_subject")
		keycloak_session_id = _identity_claim(reply, "keycloak_session_id")
		seconds = _seconds(reply)
		session_key = reply.get("session_key")
		if not isinstance(session_key, str) or not 0 < len(session_key) <= MAX_SECRET_LENGTH:
			deny()
		ends_at = requested_at + seconds
		if self._clock() >= ends_at:
			deny()
		targets = self._scope_guard.verify_opening(consent=consent, access_scope=access_scope)
		started_moment = self._moment_clock(requested_at)
		expires_moment = started_moment + timedelta(seconds=seconds)
		record_name = self._session_store.record_start(
			SupportSessionOpening(
				consent=consent,
				consent_version=consent_version,
				operator_issuer=operator_issuer,
				operator_subject=operator_subject,
				keycloak_session_id=keycloak_session_id,
				scope=_format_scope(targets, access_scope),
				started_at=started_moment,
				expires_at=expires_moment,
				access_scope=access_scope,
			)
		)
		frappe.local.login_manager.login_as(user)
		# Keep the deadline and record name after credential eviction, so expiry records ended_at.
		frappe.cache.set_value(
			DEADLINE_PREFIX + frappe.session.sid, ends_at, expires_in_sec=seconds + HISTORY_WINDOW
		)
		frappe.cache.set_value(
			RECORD_PREFIX + frappe.session.sid, record_name, expires_in_sec=seconds + HISTORY_WINDOW
		)
		frappe.cache.set_value(
			CACHE_PREFIX + frappe.session.sid,
			{
				"consent": consent,
				"access_scope": access_scope,
				"session_key": session_key,
				"ends_at": ends_at,
				"record_name": record_name,
			},
			expires_in_sec=seconds,
		)
		return {"user": user, "expires_in": seconds}

	def _end(self, sid: str, reason: str, *, record_name: str | None = None) -> None:
		resolved_record = record_name
		if not isinstance(resolved_record, str) or not resolved_record:
			cached_record = frappe.cache.get_value(RECORD_PREFIX + sid)
			if isinstance(cached_record, str) and cached_record:
				resolved_record = cached_record
		self._session_store.record_end(resolved_record, self._moment_clock(self._clock()))
		frappe.cache.delete_value(DEADLINE_PREFIX + sid)
		frappe.cache.delete_value(RECORD_PREFIX + sid)
		frappe.cache.delete_value(CACHE_PREFIX + sid)
		from frappe.sessions import delete_session

		frappe.logger("support_session", allow_site=True).info("%s for %s", reason, frappe.session.user)
		delete_session(sid, reason=reason)
		deny()

	def check_request(self) -> None:
		"""Recheck the consent and active scope behind every request of the support user."""
		user = frappe.conf.get(SUPPORT_USER_KEY)
		session = getattr(frappe, "session", None)
		if not user or session is None or session.user != user:
			return
		sid = session.sid
		record = frappe.cache.get_value(CACHE_PREFIX + sid)
		record_name = record.get("record_name") if isinstance(record, dict) else None
		deadline = (
			record.get("ends_at")
			if isinstance(record, dict)
			else frappe.cache.get_value(DEADLINE_PREFIX + sid)
		)
		if not isinstance(deadline, int | float):
			self._end(sid, "Support session binding missing", record_name=record_name)
		if self._clock() >= deadline:
			self._end(sid, "Support consent expired", record_name=record_name)
		if not isinstance(record, dict):
			self._end(sid, "Support session binding missing", record_name=record_name)
		bound_scope = record.get("access_scope", SCOPE_VIEW)
		if not isinstance(bound_scope, str) or bound_scope not in ENABLED_SUPPORT_SCOPES:
			self._end(sid, "Support session verification failed", record_name=record_name)
		if frappe.get_request_header("Authorization"):
			deny()
		try:
			# Roles can change while the session is open. An administrator role ends it.
			_support_user()
			reply = self._press_caller(
				CHECK_METHOD, {"session_key": record["session_key"], "site": frappe.local.site}
			)
			if _consent(reply) != record["consent"]:
				deny()
			if _support_scope(reply) != bound_scope:
				deny()
			_seconds(reply)
		except _ConsentRevokedError:
			self._end(sid, "Support consent revoked", record_name=record_name)
		except frappe.PermissionError:
			self._end(
				sid,
				"Support consent expired"
				if self._clock() >= deadline
				else "Support session verification failed",
				record_name=record_name,
			)
		if self._clock() >= deadline:
			self._end(sid, "Support consent expired", record_name=record_name)
		self._scope_guard.verify_request(consent=record["consent"], access_scope=bound_scope)


def _default_service() -> SupportSessionService:
	return SupportSessionService()


def start(ticket: str) -> dict:
	"""Open a support session from a Press ticket. The browser never receives the Press session key."""
	return _default_service().start(ticket)


def check_request() -> None:
	"""Recheck the consent behind every request of the support user. Other users are untouched."""
	_default_service().check_request()
