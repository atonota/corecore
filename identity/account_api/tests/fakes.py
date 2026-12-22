# SPDX-License-Identifier: MIT
"""Fakes for the account API tests. All data is made up."""

from __future__ import annotations

from collections.abc import Mapping

from account_api.config import Settings
from account_api.server import TokenRejected

ISSUER = "http://identity.localhost:5070/realms/idpass"
SUBJECT = "4f1c2a7e-0000-4000-8000-000000000001"
OTHER_SUBJECT = "4f1c2a7e-0000-4000-8000-000000000002"
CURRENT_SID = "sid-current"
PHONE_SID = "sid-phone"
OTHER_USER_SID = "sid-other-user"
PANEL = "panel-web"
READ = "account.sessions.read"
# Made-up values. They are built, not written as one literal, so no scanner mistakes them for real keys.
MADE_UP_KEY = "made-up-" + "client-key"
PLANTED = "planted-" + "leak"
REVOKE = "account.sessions.revoke"


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "issuer": ISSUER,
        "jwks_url": "http://keycloak:8080/realms/idpass/protocol/openid-connect/certs",
        "audience": "account-api",
        "panel_azp": frozenset({PANEL, "panel-mobile"}),
        "keycloak_url": "http://keycloak:8080",
        "realm": "idpass",
        "client_id": "account-api-sessions",
        "client_secret": MADE_UP_KEY,
        "device_types": {"panel-web": "web", "panel-mobile": "mobile"},
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def user_claims(**overrides: object) -> dict[str, object]:
    claims: dict[str, object] = {
        "iss": ISSUER,
        "sub": SUBJECT,
        "aud": "account-api",
        "azp": PANEL,
        "typ": "Bearer",
        "sid": CURRENT_SID,
        "scope": f"openid {READ} {REVOKE}",
        "preferred_username": "deneme.kisi",
        # The person signed in long ago. Ending one's own session needs no fresh sign-in.
        "auth_time": 1_000,
    }
    claims.update(overrides)
    return claims


class FakeVerifier:
    """Maps a token string to its claims. An unknown token is rejected like a bad signature."""

    def __init__(self) -> None:
        self.tokens: dict[str, Mapping[str, object]] = {}
        self.calls = 0

    def __call__(self, token: str) -> Mapping[str, object]:
        self.calls += 1
        if token not in self.tokens:
            raise TokenRejected("invalid_signature")
        return self.tokens[token]


def raw_session(sid: str, user_id: str, client: str, ip: str) -> dict[str, object]:
    """A session as the Keycloak admin API returns it, with fields the API must never pass on."""
    return {
        "id": sid,
        "username": "deneme.kisi",
        "userId": user_id,
        "ipAddress": ip,
        "start": 1_795_000_000_000,
        "lastAccess": 1_795_000_600_000,
        "rememberMe": False,
        "clients": {"c-uuid": client},
        # Planted fields. A leak would show up in the reply.
        "password": PLANTED,
        "token": PLANTED,
    }


class FakeKeycloak:
    def __init__(self) -> None:
        self.sessions: dict[str, list[dict[str, object]]] = {
            SUBJECT: [
                raw_session(CURRENT_SID, SUBJECT, "panel-web", "203.0.113.45"),
                raw_session(PHONE_SID, SUBJECT, "panel-mobile", "2001:db8:abcd:12::1"),
            ],
            OTHER_SUBJECT: [raw_session(OTHER_USER_SID, OTHER_SUBJECT, "panel-web", "198.51.100.7")],
        }
        self.deleted: list[str] = []
        self.looked_up: list[str] = []

    def user_sessions(self, user_id: str) -> list[dict[str, object]]:
        self.looked_up.append(user_id)
        return [dict(s) for s in self.sessions.get(user_id, [])]

    def delete_session(self, session_id: str) -> None:
        self.deleted.append(session_id)
        for rows in self.sessions.values():
            rows[:] = [row for row in rows if row["id"] != session_id]
