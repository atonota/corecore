# SPDX-License-Identifier: MIT
"""Start the account API: `python -m account_api`."""

from __future__ import annotations

import logging
import os

from account_api.config import Settings
from account_api.keycloak import KeycloakSessions
from account_api.server import TokenRejected, Verifier, make_server

LEEWAY_SECONDS = 30
JWKS_TTL_SECONDS = 600


def build_verifier(settings: Settings) -> Verifier:
    """The shared `oidc_verify` library checks signature, issuer, `aud` and `azp`."""
    import oidc_verify

    cache = oidc_verify.JwksCache(settings.jwks_url, ttl_seconds=JWKS_TTL_SECONDS)

    def verify(token: str) -> dict:
        try:
            return oidc_verify.verify_access_token(
                token,
                cache=cache,
                issuer=settings.issuer,
                audience=settings.audience,
                allowed_azp=settings.panel_azp,
                leeway=LEEWAY_SECONDS,
            )
        except oidc_verify.TokenError as error:
            raise TokenRejected(getattr(error, "code", "invalid")) from None

    return verify


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    settings = Settings.from_env(os.environ)
    sessions = KeycloakSessions(settings.keycloak_url, settings.realm, settings.client_id, settings.client_secret)
    host = os.environ.get("ACCOUNT_API_HOST", "127.0.0.1")
    port = int(os.environ.get("ACCOUNT_API_PORT", "8095"))
    make_server(settings, build_verifier(settings), sessions, host=host, port=port).serve_forever()
