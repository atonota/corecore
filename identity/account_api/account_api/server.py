# SPDX-License-Identifier: MIT
"""HTTP server of the account API.

Rules (decision note 0024, feature 1):

- Every route carries the version prefix `/v1/`. There is no route that lists many users.
- Every call verifies the token: signature, issuer, audience (`aud`), panel client (`azp`),
  the route's own scope and that the token's session is still open.
- The person comes only from the token's `(iss, sub)` pair. A person named in the body or the
  query is ignored.
- A service account token cannot do account work.
- Ending one's own session needs no fresh sign-in.
- Every reply carries `Cache-Control: no-store`.
- Every call is written to the audit log: panel, person, action, outcome and time.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Protocol
from urllib.parse import urlsplit

from account_api.config import Settings
from account_api.keycloak import KeycloakError

_LOG = logging.getLogger("account_api")
_AUDIT = logging.getLogger("account_api.audit")

READ_SCOPE = "account.sessions.read"
REVOKE_SCOPE = "account.sessions.revoke"
# Route -> (method, scope, action name). Each action has its own scope.
ROUTES: dict[str, tuple[str, str]] = {
    "/v1/sessions": ("GET", READ_SCOPE),
    "/v1/sessions/revoke": ("POST", REVOKE_SCOPE),
}
_ACTIONS = {"/v1/sessions": "sessions.list", "/v1/sessions/revoke": "sessions.revoke"}

MAX_BODY_BYTES = 4096
SESSION_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_SERVICE_ACCOUNT_PREFIX = "service-account-"

Reply = tuple[int, dict[str, object]]
Verifier = Callable[[str], Mapping[str, object]]


class TokenRejected(Exception):
    """The token is invalid or could not be verified."""


class Sessions(Protocol):
    def user_sessions(self, user_id: str) -> list[dict[str, object]]: ...

    def delete_session(self, session_id: str) -> None: ...


class _Refused(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status = status
        self.error = error


class Caller:
    """The person behind a verified token. Nothing here comes from the request body."""

    def __init__(self, issuer: str, subject: str, session_id: str, panel: str) -> None:
        self.issuer = issuer
        self.subject = subject
        self.session_id = session_id
        self.panel = panel


def _iso(milliseconds: object) -> str | None:
    if not isinstance(milliseconds, (int, float)) or isinstance(milliseconds, bool):
        return None
    moment = dt.datetime.fromtimestamp(milliseconds / 1000, dt.UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def approximate_location(address: object) -> str | None:
    """The network of an address, never the address itself: /24 for IPv4, /48 for IPv6."""
    if not isinstance(address, str):
        return None
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return None
    prefix = 24 if parsed.version == 4 else 48
    return str(ipaddress.ip_network(f"{parsed}/{prefix}", strict=False))


def _is_service_account(claims: Mapping[str, object]) -> bool:
    username = claims.get("preferred_username")
    if isinstance(username, str) and username.startswith(_SERVICE_ACCOUNT_PREFIX):
        return True
    # Keycloak adds the client id to client-credentials tokens. A person's token has none.
    if "client_id" in claims or "clientId" in claims:
        return True
    # A client-credentials token has no sign-in session.
    sid = claims.get("sid")
    return not (isinstance(sid, str) and sid)


class _Api:
    def __init__(self, settings: Settings, verifier: Verifier, sessions: Sessions) -> None:
        self._settings = settings
        self._verify = verifier
        self._sessions = sessions

    def caller(self, headers: Mapping[str, str], scope: str) -> Caller:
        # A browser cookie never authorizes this API (docs/sozlesmeler.md, section 3).
        if headers.get("Cookie"):
            raise _Refused(401, "unauthorized")
        scheme, _, token = (headers.get("Authorization") or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise _Refused(401, "unauthorized")
        try:
            claims = self._verify(token.strip())
        except TokenRejected:
            raise _Refused(401, "unauthorized") from None
        except Exception as error:  # a crashing verifier must still refuse
            _LOG.error("token verifier failed: %s", type(error).__name__)
            raise _Refused(401, "unauthorized") from None
        issuer, subject, panel = claims.get("iss"), claims.get("sub"), claims.get("azp")
        if issuer != self._settings.issuer or not isinstance(subject, str) or not subject:
            raise _Refused(401, "unauthorized")
        if not isinstance(panel, str) or panel not in self._settings.panel_azp:
            raise _Refused(401, "unauthorized")
        if _is_service_account(claims):
            raise _Refused(403, "service_account")
        granted = claims.get("scope")
        if not isinstance(granted, str) or scope not in granted.split():
            raise _Refused(403, "insufficient_scope")
        return Caller(issuer, subject, str(claims["sid"]), panel)

    def open_sessions(self, caller: Caller) -> list[dict[str, object]]:
        """The caller's open sessions. The token's own session must be one of them."""
        rows = self._sessions.user_sessions(caller.subject)
        if not any(row.get("id") == caller.session_id for row in rows):
            raise _Refused(401, "session_ended")
        return rows

    def _device_type(self, row: Mapping[str, object]) -> str:
        clients = row.get("clients")
        kinds = {self._settings.device_types.get(c) for c in clients.values()} if isinstance(clients, dict) else set()
        kinds.discard(None)
        return kinds.pop() if len(kinds) == 1 else "unknown"  # type: ignore[return-value]

    def list_sessions(self, caller: Caller, _body: bytes) -> Reply:
        rows = self.open_sessions(caller)
        # Only these fields leave the API. Every other Keycloak field is dropped.
        sessions = [
            {
                "id": str(row["id"]),
                "current": row["id"] == caller.session_id,
                "device_type": self._device_type(row),
                "started_at": _iso(row.get("start")),
                "last_seen_at": _iso(row.get("lastAccess")),
                "approximate_location": approximate_location(row.get("ipAddress")),
            }
            for row in rows
            if isinstance(row.get("id"), str)
        ]
        return 200, {"sessions": sessions}

    def revoke_session(self, caller: Caller, body: bytes) -> Reply:
        try:
            payload = json.loads(body or b"null")
        except ValueError:
            raise _Refused(400, "bad_request") from None
        # Only `session_id` is read. A person named in the body is ignored.
        session_id = payload.get("session_id") if isinstance(payload, dict) else None
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise _Refused(400, "bad_request")
        rows = self.open_sessions(caller)
        # A session of someone else and a closed session get the same answer.
        if not any(row.get("id") == session_id for row in rows):
            raise _Refused(404, "not_found")
        self._sessions.delete_session(session_id)
        return 200, {"session_id": session_id, "revoked": True}


def _audit(when: float, caller: Caller | None, action: str, outcome: str) -> None:
    record = {
        "time": dt.datetime.fromtimestamp(when, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "panel": caller.panel if caller else None,
        "user": {"iss": caller.issuer, "sub": caller.subject} if caller else None,
        "action": action,
        "outcome": outcome,
    }
    _AUDIT.info(json.dumps(record, sort_keys=True))


def make_server(
    settings: Settings,
    verifier: Verifier,
    sessions: Sessions,
    *,
    host: str,
    port: int,
    clock: Callable[[], float] = time.time,
    request_timeout: float = 10.0,
) -> HTTPServer:
    api = _Api(settings, verifier, sessions)
    handlers = {"/v1/sessions": api.list_sessions, "/v1/sessions/revoke": api.revoke_session}

    class RequestHandler(BaseHTTPRequestHandler):
        server_version = "account_api"
        sys_version = ""
        timeout = request_timeout

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            action = _ACTIONS.get(path, "unknown")
            caller: Caller | None = None
            try:
                status, body, caller = self._handle(path)
                outcome = "ok"
            except _Refused as refusal:
                status, body, outcome = refusal.status, {"error": refusal.error}, refusal.error
                caller = getattr(self, "_caller", None)
            except KeycloakError as error:
                _LOG.error("identity server failed on %s: %s", action, error)
                status, body, outcome = 502, {"error": "upstream_failed"}, "upstream_failed"
                caller = getattr(self, "_caller", None)
            _audit(clock(), caller, action, outcome)
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_GET

        def _handle(self, path: str) -> tuple[int, dict[str, object], Caller]:
            self._caller = None
            route = ROUTES.get(path)
            if route is None:
                self.close_connection = True
                raise _Refused(404, "not_found")
            method, scope = route
            if self.command != method:
                self.close_connection = True
                raise _Refused(405, "method_not_allowed")
            body = self._read_body()
            caller = api.caller(self.headers, scope)
            self._caller = caller
            status, reply = handlers[path](caller, body)
            return status, reply, caller

        def _read_body(self) -> bytes:
            raw_length = (self.headers.get("Content-Length") or "0").strip()
            if not raw_length.isdigit() or int(raw_length) > MAX_BODY_BYTES:
                self.close_connection = True
                raise _Refused(413, "too_large")
            return self.rfile.read(int(raw_length))

        def log_message(self, format: str, *args: object) -> None:
            # The audit log names the action. Nothing the client wrote is logged here.
            pass

    return HTTPServer((host, port), RequestHandler)
