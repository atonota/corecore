# SPDX-License-Identifier: MIT
"""HTTP tests of the account API. Every request goes through the real HTTP path (D-6)."""

from __future__ import annotations

import json
import threading
import unittest
import http.client

from account_api.server import ROUTES, make_server

from . import fakes
from .fakes import CURRENT_SID, OTHER_SUBJECT, OTHER_USER_SID, PHONE_SID, READ, REVOKE, SUBJECT, FakeKeycloak, FakeVerifier
from .test_contract import find_forbidden


# Names the fake verifier maps to claims. An empty name sends no token at all.
USER, SERVICE, FORGED = "user", "service", "forged"


class ApiCase(unittest.TestCase):
    def setUp(self) -> None:
        self.keycloak = FakeKeycloak()
        self.verifier = FakeVerifier()
        self.verifier.tokens[USER] = fakes.user_claims()
        self.server = make_server(
            fakes.settings(), self.verifier, self.keycloak, host="127.0.0.1", port=0, clock=lambda: 1_795_000_900.0
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(
        self, method: str, path: str, bearer: str | None = None, body: object = None, headers: dict | None = None
    ) -> tuple[int, dict, dict]:
        """Send one request. Without `bearer` the request carries the person's normal token."""
        payload = None if body is None else json.dumps(body).encode()
        request_headers = dict(headers or {})
        if bearer != "":
            request_headers["Authorization"] = f"Bearer {bearer or USER}"
        if payload is not None:
            request_headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        try:
            connection.request(method, path, body=payload, headers=request_headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read()), dict(response.getheaders())
        finally:
            connection.close()

    def audit(self, method: str, path: str, **kwargs: object) -> tuple[int, dict, list[dict]]:
        with self.assertLogs("account_api.audit", level="INFO") as logs:
            status, body, _ = self.call(method, path, **kwargs)  # type: ignore[arg-type]
        return status, body, [json.loads(line.split(":", 2)[2]) for line in logs.output]


class SessionListTests(ApiCase):
    def test_lists_only_device_type_time_and_approximate_place(self) -> None:
        status, body, headers = self.call("GET", "/v1/sessions")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        rows = {row["id"]: row for row in body["sessions"]}
        self.assertEqual(set(rows), {CURRENT_SID, PHONE_SID})
        for row in rows.values():
            self.assertEqual(set(row), {"id", "current", "device_type", "started_at", "last_seen_at", "approximate_location"})
        self.assertEqual(rows[CURRENT_SID]["device_type"], "web")
        self.assertTrue(rows[CURRENT_SID]["current"])
        self.assertEqual(rows[PHONE_SID]["device_type"], "mobile")
        self.assertFalse(rows[PHONE_SID]["current"])
        self.assertEqual(rows[CURRENT_SID]["started_at"], "2026-11-18T11:06:40Z")
        self.assertEqual(rows[CURRENT_SID]["last_seen_at"], "2026-11-18T11:16:40Z")
        # The full address is never shown. Only the network is.
        self.assertEqual(rows[CURRENT_SID]["approximate_location"], "203.0.113.0/24")
        self.assertEqual(rows[PHONE_SID]["approximate_location"], "2001:db8:abcd::/48")
        self.assertEqual(find_forbidden(body), [])
        self.assertNotIn("203.0.113.45", json.dumps(body))

    def test_unknown_client_is_an_unknown_device(self) -> None:
        self.keycloak.sessions[SUBJECT][1]["clients"] = {"x": "some-other-client"}
        self.keycloak.sessions[SUBJECT][1]["ipAddress"] = "not-an-address"
        _, body, _ = self.call("GET", "/v1/sessions")
        phone = next(row for row in body["sessions"] if row["id"] == PHONE_SID)
        self.assertEqual(phone["device_type"], "unknown")
        self.assertIsNone(phone["approximate_location"])

    def test_list_needs_its_own_scope(self) -> None:
        self.verifier.tokens[USER] = fakes.user_claims(scope=f"openid {REVOKE}")
        status, body, headers = self.call("GET", "/v1/sessions")
        self.assertEqual((status, body), (403, {"error": "insufficient_scope"}))
        self.assertEqual(headers.get("Cache-Control"), "no-store")


class RevokeTests(ApiCase):
    def test_ends_own_session_without_a_fresh_sign_in(self) -> None:
        status, body, headers = self.call("POST", "/v1/sessions/revoke", body={"session_id": PHONE_SID})
        self.assertEqual((status, body), (200, {"session_id": PHONE_SID, "revoked": True}))
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(self.keycloak.deleted, [PHONE_SID])

    def test_user_id_in_the_body_is_ignored(self) -> None:
        # The body names another person. The API reads the person only from the token.
        status, _, _ = self.call(
            "POST",
            "/v1/sessions/revoke",
            body={"session_id": OTHER_USER_SID, "sub": OTHER_SUBJECT, "user_id": OTHER_SUBJECT, "iss": "x"},
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.keycloak.deleted, [])
        self.assertNotIn(OTHER_SUBJECT, self.keycloak.looked_up)
        status, body, _ = self.call("GET", "/v1/sessions?sub=" + OTHER_SUBJECT, body=None)
        self.assertEqual(status, 200)
        self.assertNotIn(OTHER_USER_SID, json.dumps(body))
        self.assertEqual(set(self.keycloak.looked_up), {SUBJECT})

    def test_revoke_needs_its_own_scope(self) -> None:
        self.verifier.tokens[USER] = fakes.user_claims(scope=f"openid {READ}")
        status, body, _ = self.call("POST", "/v1/sessions/revoke", body={"session_id": PHONE_SID})
        self.assertEqual((status, body), (403, {"error": "insufficient_scope"}))
        self.assertEqual(self.keycloak.deleted, [])

    def test_bad_session_id_is_refused(self) -> None:
        for payload in ({}, {"session_id": ""}, {"session_id": "a/b"}, {"session_id": 5}, ["x"]):
            with self.subTest(payload=payload):
                status, body, _ = self.call("POST", "/v1/sessions/revoke", body=payload)
                self.assertEqual((status, body), (400, {"error": "bad_request"}))
        self.assertEqual(self.keycloak.deleted, [])


class TokenTests(ApiCase):
    def test_service_account_cannot_do_account_work(self) -> None:
        for claims in (
            fakes.user_claims(preferred_username="service-account-panel-web"),
            fakes.user_claims(client_id="panel-web"),
            fakes.user_claims(sid=None),
        ):
            self.verifier.tokens[SERVICE] = {k: v for k, v in claims.items() if v is not None}
            for method, path, body in (("GET", "/v1/sessions", None), ("POST", "/v1/sessions/revoke", {"session_id": PHONE_SID})):
                with self.subTest(claims=claims, path=path):
                    status, reply, _ = self.call(method, path, bearer=SERVICE, body=body)
                    self.assertEqual((status, reply), (403, {"error": "service_account"}))
        self.assertEqual(self.keycloak.deleted, [])

    def test_ended_session_is_refused(self) -> None:
        self.keycloak.sessions[SUBJECT] = [s for s in self.keycloak.sessions[SUBJECT] if s["id"] != CURRENT_SID]
        for method, path, body in (("GET", "/v1/sessions", None), ("POST", "/v1/sessions/revoke", {"session_id": PHONE_SID})):
            with self.subTest(path=path):
                status, reply, _ = self.call(method, path, body=body)
                self.assertEqual((status, reply), (401, {"error": "session_ended"}))
        self.assertEqual(self.keycloak.deleted, [])

    def test_token_checked_on_every_call(self) -> None:
        self.call("GET", "/v1/sessions")
        self.call("GET", "/v1/sessions")
        self.assertEqual(self.verifier.calls, 2)
        # Ending the current session ends the token too.
        self.call("POST", "/v1/sessions/revoke", body={"session_id": CURRENT_SID})
        status, reply, _ = self.call("GET", "/v1/sessions")
        self.assertEqual((status, reply), (401, {"error": "session_ended"}))

    def test_bad_or_missing_token_is_refused(self) -> None:
        for bearer, headers in (("", {}), (FORGED, {}), (USER, {"Cookie": "sid=x"})):
            with self.subTest(bearer=bearer, headers=headers):
                status, reply, response_headers = self.call("GET", "/v1/sessions", bearer=bearer, headers=headers)
                self.assertEqual((status, reply), (401, {"error": "unauthorized"}))
                self.assertEqual(response_headers.get("Cache-Control"), "no-store")

    def test_other_issuer_or_empty_subject_is_refused(self) -> None:
        for claims in (fakes.user_claims(iss="http://other/realms/x"), fakes.user_claims(sub=""), fakes.user_claims(sub=None)):
            self.verifier.tokens[USER] = claims
            with self.subTest(claims=claims):
                status, reply, _ = self.call("GET", "/v1/sessions")
                self.assertEqual((status, reply), (401, {"error": "unauthorized"}))


class RouteTests(ApiCase):
    def test_every_route_is_versioned(self) -> None:
        for path in ROUTES:
            self.assertTrue(path.startswith("/v1/"), path)

    def test_no_bulk_user_list(self) -> None:
        for path in ("/v1/users", "/v1/sessions/all", "/v1/admin/sessions", "/sessions"):
            with self.subTest(path=path):
                status, reply, headers = self.call("GET", path)
                self.assertEqual((status, reply), (404, {"error": "not_found"}))
                self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(set(ROUTES), {"/v1/sessions", "/v1/sessions/revoke"})

    def test_wrong_method_is_refused(self) -> None:
        status, reply, _ = self.call("DELETE", "/v1/sessions")
        self.assertEqual((status, reply), (405, {"error": "method_not_allowed"}))


class AuditTests(ApiCase):
    def test_every_call_is_written_with_panel_user_action_and_time(self) -> None:
        _, _, records = self.audit("GET", "/v1/sessions")
        self.assertEqual(
            records,
            [{
                "time": "2026-11-18T11:21:40Z",
                "panel": "panel-web",
                "user": {"iss": fakes.ISSUER, "sub": SUBJECT},
                "action": "sessions.list",
                "outcome": "ok",
            }],
        )
        _, _, records = self.audit("POST", "/v1/sessions/revoke", body={"session_id": PHONE_SID})
        self.assertEqual((records[0]["action"], records[0]["outcome"]), ("sessions.revoke", "ok"))

    def test_refused_calls_are_written_too(self) -> None:
        _, _, records = self.audit("GET", "/v1/sessions", bearer=FORGED)
        self.assertEqual(records[0]["outcome"], "unauthorized")
        self.assertIsNone(records[0]["panel"])
        self.assertIsNone(records[0]["user"])
        _, _, records = self.audit("GET", "/v1/users")
        self.assertEqual((records[0]["action"], records[0]["outcome"]), ("unknown", "not_found"))

    def test_audit_keeps_no_secret_or_address(self) -> None:
        _, _, records = self.audit("POST", "/v1/sessions/revoke", body={"session_id": PHONE_SID})
        text = json.dumps(records)
        self.assertNotIn("Bearer", text)
        self.assertNotIn("203.0.113", text)
        self.assertEqual(find_forbidden(records), [])


if __name__ == "__main__":
    unittest.main()
