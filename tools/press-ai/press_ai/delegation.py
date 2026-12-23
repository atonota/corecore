# SPDX-License-Identifier: MIT
"""Press OAuth2 grant held for one user (G-28, identity mode `delegated`).

The grant comes from Press's own OAuth2 provider (Frappe OAuth Client / OAuth Bearer Token). Frappe accepts it as
`Authorization: Bearer <token>`. The grant lives in process memory only: it is never written to disk, logs, tool
output or proposal state, and a refresh token is refused outright so nothing long-lived is kept.

A Keycloak login or a Keycloak token is not a Press grant. Keycloak access tokens are signed JWTs issued by the
realm; Frappe OAuth access tokens are opaque random strings issued by the Press site itself. Both the issuer and the
token shape are checked here, and Press checks the token again on every request.
"""

from __future__ import annotations

import datetime as dt
import re
from urllib.parse import urlsplit

from .errors import ConfigError

# Frappe's OAuth server uses oauthlib's random token generator: an opaque string without dots (a JWT has two).
_OPAQUE_TOKEN = re.compile(r"[A-Za-z0-9_~+/-]{16,512}")
_USER = re.compile(r"[^\s]{1,140}")


def origin(url: str) -> str:
    parts = urlsplit(url if isinstance(url, str) else "")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc.lower()}"


class DelegatedGrant:
    __slots__ = ("_token", "expires_at", "source", "target", "user")

    def __init__(self, access_token: str, user: str, target: str, issuer: str, expires_at: dt.datetime, **extra):
        if extra:
            # Refresh tokens and any other field are refused: the grant must stay short-lived and memory-only.
            raise ConfigError(
                "A delegated grant takes only access_token, user, target, issuer and expires_at; "
                "refresh tokens are not kept",
                code="delegated_grant_invalid",
            )
        if not isinstance(access_token, str) or not _OPAQUE_TOKEN.fullmatch(access_token):
            raise ConfigError(
                "The token is not a Press OAuth2 access token (a Keycloak token cannot replace it)",
                code="delegated_not_press_grant",
            )
        target_origin = origin(target)
        if not target_origin:
            raise ConfigError("The grant has no valid Press target", code="delegated_grant_invalid")
        if origin(issuer) != target_origin:
            raise ConfigError(
                "The grant was not issued by the Press site it targets (a Keycloak login cannot replace a Press grant)",
                code="delegated_not_press_grant",
            )
        if not isinstance(user, str) or not _USER.fullmatch(user) or user == "Guest":
            raise ConfigError("The grant has no valid Press user", code="delegated_grant_invalid")
        if not isinstance(expires_at, dt.datetime) or expires_at.utcoffset() is None:
            raise ConfigError("The grant needs a timezone-aware expiry", code="delegated_grant_invalid")
        self._token = access_token
        self.user = user
        self.target = target_origin
        self.expires_at = expires_at
        self.source = "delegated_grant"

    def check(self, base_url: str, now: dt.datetime) -> None:
        if self.target != origin(base_url):
            raise ConfigError("The grant is for another Press host", code="delegated_wrong_target")
        if now >= self.expires_at:
            raise ConfigError(
                "The Press grant has expired; the user must authorise again", code="delegated_grant_expired"
            )

    def authorization(self) -> str:
        return "Bearer " + self._token

    def secret_values(self) -> list:
        return [self._token]

    def __repr__(self) -> str:
        return f"DelegatedGrant(user={self.user!r}, target={self.target!r}, value=<redacted>)"
