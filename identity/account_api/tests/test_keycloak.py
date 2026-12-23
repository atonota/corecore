# SPDX-License-Identifier: MIT
"""The Keycloak client uses its own client-credentials token and calls only the two admin routes it needs."""

from __future__ import annotations

import json
import unittest

from account_api.keycloak import KeycloakError, KeycloakSessions


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, bytes | None]] = []
        self.replies: list[tuple[int, bytes]] = []

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
        self.calls.append((method, url, headers, body))
        return self.replies.pop(0)


def token_reply(access_token: str) -> tuple[int, bytes]:
    return 200, json.dumps({"access_token": access_token, "expires_in": 300}).encode()


class KeycloakTests(unittest.TestCase):
    def setUp(self) -> None:
        self.transport = FakeTransport()
        self.now = 0.0
        self.client = KeycloakSessions(
            "http://keycloak:8080", "idpass", "account-api-sessions", "made-up-secret",
            transport=self.transport, clock=lambda: self.now,
        )

    def test_lists_sessions_with_a_client_credentials_token(self) -> None:
        self.transport.replies = [token_reply("svc-1"), (200, b'[{"id": "s1"}]')]
        self.assertEqual(self.client.user_sessions("u-1"), [{"id": "s1"}])
        method, url, _, body = self.transport.calls[0]
        self.assertEqual((method, url), ("POST", "http://keycloak:8080/realms/idpass/protocol/openid-connect/token"))
        self.assertIn(b"grant_type=client_credentials", body or b"")
        self.assertIn(b"client_id=account-api-sessions", body or b"")
        method, url, headers, _ = self.transport.calls[1]
        self.assertEqual((method, url), ("GET", "http://keycloak:8080/admin/realms/idpass/users/u-1/sessions"))
        self.assertEqual(headers["Authorization"], "Bearer svc-1")

    def test_token_is_reused_until_it_expires(self) -> None:
        self.transport.replies = [token_reply("a"), (200, b"[]"), (200, b"[]"), token_reply("b"), (200, b"[]")]
        self.client.user_sessions("u-1")
        self.client.user_sessions("u-1")
        self.now = 400.0
        self.client.user_sessions("u-1")
        tokens = [c[2].get("Authorization") for c in self.transport.calls if "/admin/" in c[1]]
        self.assertEqual(tokens, ["Bearer a", "Bearer a", "Bearer b"])

    def test_deletes_one_session(self) -> None:
        self.transport.replies = [token_reply("svc-1"), (204, b"")]
        self.client.delete_session("s-9")
        self.assertEqual(self.transport.calls[1][:2], ("DELETE", "http://keycloak:8080/admin/realms/idpass/sessions/s-9"))

    def test_ids_are_quoted_into_one_path_segment(self) -> None:
        self.transport.replies = [token_reply("svc-1"), (200, b"[]")]
        self.client.user_sessions("../../x")
        self.assertTrue(self.transport.calls[1][1].endswith("/users/..%2F..%2Fx/sessions"))

    def test_errors_raise(self) -> None:
        self.transport.replies = [token_reply("svc-1"), (500, b"")]
        with self.assertRaises(KeycloakError):
            self.client.user_sessions("u-1")
        self.transport.replies = [(401, b"")]
        self.client = KeycloakSessions("http://keycloak:8080", "idpass", "c", "s", transport=self.transport)
        with self.assertRaises(KeycloakError):
            self.client.user_sessions("u-1")


if __name__ == "__main__":
    unittest.main()
