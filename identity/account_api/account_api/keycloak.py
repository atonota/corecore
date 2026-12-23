# SPDX-License-Identifier: MIT
"""Keycloak admin calls of the account API.

The API calls two admin routes: the session list of one user and the end of one session.
It uses a client-credentials token of its own client. The token stays in memory only.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from urllib.parse import quote, urlencode

Transport = Callable[[str, str, Mapping[str, str], "bytes | None"], tuple[int, bytes]]

_EXPIRY_MARGIN_SECONDS = 30.0
_MAX_CACHE_SECONDS = 300.0


class KeycloakError(Exception):
    """Keycloak could not be reached or refused the call."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:  # type: ignore[override]
        return None


def http_transport(timeout: float) -> Transport:
    opener = urllib.request.build_opener(_NoRedirect())

    def send(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> tuple[int, bytes]:
        request = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.status, response.read(1_048_576)
        except urllib.error.HTTPError as error:
            return error.code, b""
        except (OSError, ValueError) as error:
            raise KeycloakError(type(error).__name__) from None

    return send


def _segment(raw_id: str) -> str:
    return quote(raw_id, safe="")


class KeycloakSessions:
    def __init__(
        self,
        base_url: str,
        realm: str,
        client_id: str,
        client_secret: str,
        *,
        transport: Transport | None = None,
        timeout: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._realm = _segment(realm)
        self._client_id = client_id
        self._client_secret = client_secret
        self._send = transport or http_transport(timeout)
        self._clock = clock
        self._token: tuple[str, float] | None = None

    def _service_token(self) -> str:
        if self._token and self._token[1] > self._clock():
            return self._token[0]
        form = urlencode(
            {"grant_type": "client_credentials", "client_id": self._client_id, "client_secret": self._client_secret}
        ).encode()
        status, raw = self._send(
            "POST",
            f"{self._base}/realms/{self._realm}/protocol/openid-connect/token",
            {"Content-Type": "application/x-www-form-urlencoded"},
            form,
        )
        if status != 200:
            raise KeycloakError(f"token status {status}")
        try:
            body = json.loads(raw)
            token = body["access_token"]
        except (ValueError, KeyError, TypeError):
            raise KeycloakError("token reply has no access_token") from None
        lifetime = body.get("expires_in")
        lifetime = min(float(lifetime) if isinstance(lifetime, (int, float)) else 0.0, _MAX_CACHE_SECONDS)
        self._token = (token, self._clock() + lifetime - _EXPIRY_MARGIN_SECONDS)
        return token

    def _admin(self, method: str, path: str) -> tuple[int, bytes]:
        headers = {"Authorization": f"Bearer {self._service_token()}", "Accept": "application/json"}
        return self._send(method, f"{self._base}/admin/realms/{self._realm}{path}", headers, None)

    def user_sessions(self, user_id: str) -> list[dict[str, object]]:
        status, raw = self._admin("GET", f"/users/{_segment(user_id)}/sessions")
        if status == 404:
            return []
        if status != 200:
            raise KeycloakError(f"sessions status {status}")
        try:
            rows = json.loads(raw)
        except ValueError:
            raise KeycloakError("sessions reply is not JSON") from None
        if not isinstance(rows, list):
            raise KeycloakError("sessions reply is not a list")
        return [row for row in rows if isinstance(row, dict)]

    def delete_session(self, session_id: str) -> None:
        status, _ = self._admin("DELETE", f"/sessions/{_segment(session_id)}")
        if status not in {200, 204, 404}:
            raise KeycloakError(f"delete status {status}")
