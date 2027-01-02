"""HTTP endpoint tests. Requests use the real HTTP path (D-6).

Expected status codes come from `contracts/identity_sync.openapi.yaml`.
Write rules come from section 10 of `docs/sozlesmeler.md`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request

from identity_sync.server import TokenRejected, make_server

from . import fakes
from .fakes import ORG_ID, REALM_ID, SUBJECT, WEBHOOK_SECRET, Stack, keycloak_user

NOW = 1_795_000_000
PREVIEW_TOKEN = "preview-token"  # AI agent token: read and preview only
# The service token of tenant kiraci1. The human approves on the tenant site, so this client
# executes approved work. The same client ends sessions. The two names keep the tests readable.
OPERATOR_TOKEN = "operator-token"
EXECUTE_TOKEN = "execute-token"
SESSION_TOKEN = "session-token"
OTHER_SITE_TOKEN = "other-site-token"  # the service token of tenant kiraci2
PRESS_TOKEN = "press-token"  # the Press service token: may only request an account deletion
EVENT = {"id": "e-1", "kind": "user", "type": "VERIFY_EMAIL", "realm": "platform", "time": 1, "user_id": SUBJECT}
ALL_ACTIONS = ["press.ensure_team", "tenant.change_email", "tenant.provision"]


def fake_verifier(token: str) -> dict[str, object]:
    azp = {
        OPERATOR_TOKEN: "identity-sync-operator",
        PREVIEW_TOKEN: "ai-agent",
        EXECUTE_TOKEN: "site-tenant1-service",
        SESSION_TOKEN: "site-tenant1-service",
        OTHER_SITE_TOKEN: "site-tenant2-service",
        PRESS_TOKEN: "press-service",
        "stranger-token": "baska-istemci",
    }.get(token)
    if azp is None:
        raise TokenRejected("invalid_signature")
    return {"azp": azp, "aud": "identity-sync"}


def sign(body: bytes, timestamp: int, mode: str = "execute", secret: str = WEBHOOK_SECRET) -> str:
    message = f"{timestamp}.{mode}.".encode() + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class ServerCase(unittest.TestCase):
    request_timeout = 0.5
    two_tenants = False
    # Settings that replace the test defaults for one test class.
    stack_settings: dict[str, object] = {}

    def setUp(self) -> None:
        self.stack = Stack(two_tenants=self.two_tenants, **self.stack_settings)
        self.addCleanup(self.stack.close)
        self.now = float(NOW)
        self.start_server(fake_verifier)
        # The organization of tenant kiraci1. An execute client may only invite into its own organization.
        organization = self.stack.keycloak.add_organization(ORG_ID, "tenant1")
        self.stack.keycloak.add_user(keycloak_user(), [organization])
        self._next_timestamp = NOW - 100

    def start_server(self, verifier) -> None:
        self.httpd = make_server(
            self.stack.app,
            verifier,
            host="127.0.0.1",
            port=0,
            request_timeout=self.request_timeout,
            clock=lambda: self.now,
        )
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def call(
        self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, object]:
        request = urllib.request.Request(self.base + path, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            with error:  # the error owns the response; close it
                return error.code, json.loads(error.read() or b"null")

    def timestamp(self) -> int:
        # Advance the timestamp so each request has a distinct signature.
        self._next_timestamp += 1
        return self._next_timestamp

    def post_event(self, payload: object = EVENT, *, dry_run: bool = False, path: str | None = None, mode=None):
        body = json.dumps(payload).encode()
        timestamp = self.timestamp()
        headers = {
            "Content-Type": "application/json",
            "X-Identity-Sync-Timestamp": str(timestamp),
            "X-Identity-Sync-Signature": sign(body, timestamp, mode or ("preview" if dry_run else "execute")),
        }
        target = path or ("/v1/events?dry_run=true" if dry_run else "/v1/events")
        return self.call("POST", target, body, headers)

    def post_event_raw(self, body: bytes) -> tuple[int, object]:
        timestamp = self.timestamp()
        headers = {"X-Identity-Sync-Timestamp": str(timestamp), "X-Identity-Sync-Signature": sign(body, timestamp)}
        return self.call("POST", "/v1/events", body, headers)

    def bearer(self, token: str = OPERATOR_TOKEN) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def post_json(self, path: str, payload: object, token: str | None = None) -> tuple[int, object]:
        if token is None:
            token = OPERATOR_TOKEN if path in {"/v1/reconcile", "/v1/dead-letters/replay"} else EXECUTE_TOKEN
        return self.call("POST", path, json.dumps(payload).encode(), self.bearer(token))

    def downstream_writes(self) -> list[fakes.Recorded]:
        return self.stack.press.writes() + self.stack.tenant.writes()

    def keycloak_writes(self) -> list[fakes.Recorded]:
        return [r for r in self.stack.keycloak.requests if r.method != "GET" and "/admin/" in r.path]


class HealthTest(ServerCase):
    def test_health_needs_no_credentials(self) -> None:
        self.assertEqual(self.call("GET", "/healthz"), (200, {"status": "ok"}))

    def test_unknown_path(self) -> None:
        self.assertEqual(self.call("GET", "/yok"), (404, {"error": "not_found"}))

    def test_wrong_method(self) -> None:
        self.assertEqual(self.call("GET", "/v1/events"), (405, {"error": "method_not_allowed"}))

    def test_unsupported_methods_get_json_405(self) -> None:
        for method in ("PUT", "DELETE", "PATCH"):
            with self.subTest(method=method):
                self.assertEqual(self.call(method, "/v1/events"), (405, {"error": "method_not_allowed"}))


class EventEndpointTest(ServerCase):
    def test_signed_event_is_processed(self) -> None:
        status, body = self.post_event()

        self.assertEqual((status, body), (202, {"status": "processed", "actions": ALL_ACTIONS}))
        self.assertEqual(len(self.downstream_writes()), 3)

    def test_second_delivery_is_a_duplicate(self) -> None:
        self.post_event()

        status, body = self.post_event()

        self.assertEqual((status, body["status"]), (202, "duplicate"))
        self.assertEqual(len(self.downstream_writes()), 3)

    def test_invalid_json_is_bad_request(self) -> None:
        body, timestamp = b"{bozuk", self.timestamp()
        headers = {"X-Identity-Sync-Timestamp": str(timestamp), "X-Identity-Sync-Signature": sign(body, timestamp)}

        self.assertEqual(self.call("POST", "/v1/events", body, headers), (400, {"error": "bad_request"}))

    def test_missing_field_is_bad_request(self) -> None:
        self.assertEqual(self.post_event({"id": "e-1", "kind": "user"}), (400, {"error": "bad_request"}))

    def test_large_body_is_rejected_before_processing(self) -> None:
        status, reply = self.post_event({**EVENT, "dolgu": "x" * 70000})

        self.assertEqual((status, reply), (413, {"error": "too_large"}))
        self.assertEqual(self.downstream_writes(), [])

    def test_failed_delivery_is_accepted_and_queued(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))

        status, body = self.post_event()

        self.assertEqual((status, body["status"]), (202, "dead_lettered"))

    def test_dry_run_returns_preview_and_writes_nothing(self) -> None:
        status, body = self.post_event(dry_run=True)

        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "preview")
        self.assertEqual([p["operation"] for p in body["previews"]], ALL_ACTIONS)
        self.assertEqual([p["destructive"] for p in body["previews"]], [False, False, False])
        self.assertEqual(self.downstream_writes(), [])

    def test_unclear_dry_run_value_never_executes(self) -> None:
        # The contract accepts only `true` and `false`.
        for query in ("dry_run=True", "dry_run=1", "dry_run=true&dry_run=true", "dry_run=", "dry_run=true&dry_run=false"):
            with self.subTest(query=query):
                for mode in ("execute", "preview"):
                    status, _reply = self.post_event(path=f"/v1/events?{query}", mode=mode)
                    self.assertIn(status, (400, 401))
        self.assertEqual(self.downstream_writes(), [])

    def test_dry_run_false_executes(self) -> None:
        status, body = self.post_event(path="/v1/events?dry_run=false")

        self.assertEqual((status, body["status"]), (202, "processed"))


class SignatureTest(ServerCase):
    """The signature covers the timestamp and execution mode. It cannot be used twice."""

    def send(self, body: bytes, timestamp: int | None, signature: str | None, path: str = "/v1/events"):
        headers = {"Content-Type": "application/json"}
        if timestamp is not None:
            headers["X-Identity-Sync-Timestamp"] = str(timestamp)
        if signature is not None:
            headers["X-Identity-Sync-Signature"] = signature
        return self.call("POST", path, body, headers)

    def assert_rejected(self, reply: tuple[int, object]) -> None:
        self.assertEqual(reply, (401, {"error": "bad_signature"}))
        self.assertEqual(self.downstream_writes(), [])

    def test_missing_signature_is_rejected(self) -> None:
        self.assert_rejected(self.send(json.dumps(EVENT).encode(), NOW, None))

    def test_missing_timestamp_is_rejected(self) -> None:
        body = json.dumps(EVENT).encode()
        self.assert_rejected(self.send(body, None, sign(body, NOW)))

    def test_wrong_secret_is_rejected(self) -> None:
        body = json.dumps(EVENT).encode()
        self.assert_rejected(self.send(body, NOW, sign(body, NOW, secret="baska-anahtar")))

    def test_signature_of_other_body_is_rejected(self) -> None:
        other = json.dumps({**EVENT, "id": "e-2"}).encode()
        self.assert_rejected(self.send(json.dumps(EVENT).encode(), NOW, sign(other, NOW)))

    def test_body_only_signature_is_rejected(self) -> None:
        # The old format signed only the body.
        body = json.dumps(EVENT).encode()
        old = "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        self.assert_rejected(self.send(body, NOW, old))

    def test_preview_signature_cannot_execute(self) -> None:
        # An intercepted preview request cannot execute by removing the query field.
        body = json.dumps(EVENT).encode()
        preview_signature = sign(body, NOW, "preview")

        self.assert_rejected(self.send(body, NOW, preview_signature, "/v1/events"))
        self.assert_rejected(self.send(body, NOW, preview_signature, "/v1/events?dry_run=false"))

    def test_execute_signature_cannot_be_downgraded_to_preview(self) -> None:
        body = json.dumps(EVENT).encode()
        self.assert_rejected(self.send(body, NOW, sign(body, NOW, "execute"), "/v1/events?dry_run=true"))

    def test_timestamp_outside_window_is_rejected(self) -> None:
        body = json.dumps(EVENT).encode()
        for timestamp in (NOW - 301, NOW + 301):
            with self.subTest(timestamp=timestamp):
                self.assert_rejected(self.send(body, timestamp, sign(body, timestamp)))

    def test_timestamp_at_window_edge_is_accepted(self) -> None:
        body = json.dumps(EVENT).encode()
        self.assertEqual(self.send(body, NOW - 300, sign(body, NOW - 300))[0], 202)

    def test_tampered_timestamp_is_rejected(self) -> None:
        body = json.dumps(EVENT).encode()
        self.assert_rejected(self.send(body, NOW, sign(body, NOW - 5)))

    def test_non_numeric_timestamp_is_rejected(self) -> None:
        body = json.dumps(EVENT).encode()
        headers = {"X-Identity-Sync-Timestamp": "abc", "X-Identity-Sync-Signature": sign(body, NOW)}
        self.assert_rejected(self.call("POST", "/v1/events", body, headers))

    def test_same_signature_is_rejected_the_second_time(self) -> None:
        body = json.dumps(EVENT).encode()
        signature = sign(body, NOW)

        self.assertEqual(self.send(body, NOW, signature)[0], 202)
        writes = len(self.downstream_writes())
        second = self.send(body, NOW, signature)

        self.assertEqual(second, (401, {"error": "bad_signature"}))
        self.assertEqual(len(self.downstream_writes()), writes)

    def test_preview_signature_is_single_use_too(self) -> None:
        body = json.dumps(EVENT).encode()
        signature = sign(body, NOW, "preview")

        self.assertEqual(self.send(body, NOW, signature, "/v1/events?dry_run=true")[0], 200)
        self.assertEqual(self.send(body, NOW, signature, "/v1/events?dry_run=true")[0], 401)

    def test_service_token_does_not_open_event_endpoint(self) -> None:
        status, _reply = self.call("POST", "/v1/events", json.dumps(EVENT).encode(), self.bearer())

        self.assertEqual(status, 401)


class ForkedListenerTest(ServerCase):
    """The Keycloak event listener fork of the kimlik-realm job (gap list, item 1).

    FORK_BODY is built the way the fork's EventPayloads builds a user event. FORK_SIGNATURE was
    produced by the fork's own WebhookSigner.java (kimlik-realm branch, commit 750e384) for
    the secret "test-webhook-secret", the timestamp 1795000000 and the mode "execute".
    It is not computed by this code base, so it is an independent expected value.
    """

    FORK_BODY = b'{"id":"k-fork-1","time":1795000000000,"type":"VERIFY_EMAIL","realmId":"7c9e6679-7425-40de-944b-e07fc1f90ae7","clientId":"press","userId":"11111111-1111-4111-8111-111111111111"}'
    FORK_SIGNATURE = "sha256=164ff260a1cd1aa8e32a399124f096ce4b759a43dee1c0aa4fe3aa8832c18e30"

    def send(self, body: bytes, signature: str, timestamp: int = NOW) -> tuple[int, object]:
        headers = {
            "Content-Type": "application/json",
            "X-Identity-Sync-Timestamp": str(timestamp),
            "X-Identity-Sync-Signature": signature,
        }
        return self.call("POST", "/v1/events", body, headers)

    def test_signature_made_by_the_fork_is_accepted(self) -> None:
        status, body = self.send(self.FORK_BODY, self.FORK_SIGNATURE)

        self.assertEqual((status, body["status"]), (202, "processed"))

    def test_python_helper_and_fork_agree(self) -> None:
        self.assertEqual(sign(self.FORK_BODY, NOW, "execute"), self.FORK_SIGNATURE)

    def test_broken_fork_signature_is_rejected(self) -> None:
        broken = self.FORK_SIGNATURE[:-1] + ("0" if self.FORK_SIGNATURE[-1] != "0" else "1")

        self.assertEqual(self.send(self.FORK_BODY, broken), (401, {"error": "bad_signature"}))
        self.assertEqual(self.downstream_writes(), [])

    def test_old_fork_timestamp_is_rejected(self) -> None:
        # The fork signed at NOW. The server clock is 301 seconds later.
        self.now = float(NOW + 301)

        self.assertEqual(self.send(self.FORK_BODY, self.FORK_SIGNATURE), (401, {"error": "bad_signature"}))
        self.assertEqual(self.downstream_writes(), [])

    def test_fork_signature_does_not_fit_a_changed_body(self) -> None:
        changed = self.FORK_BODY.replace(b"k-fork-1", b"k-fork-2")

        self.assertEqual(self.send(changed, self.FORK_SIGNATURE), (401, {"error": "bad_signature"}))


class KeycloakFormatTest(ServerCase):
    """Keycloak's native event format. `realmId` is the internal realm id, not its name."""

    def test_native_event_with_configured_realm_id_is_processed(self) -> None:
        native = {"id": "k-1", "time": 1, "type": "VERIFY_EMAIL", "realmId": REALM_ID, "userId": SUBJECT}

        status, body = self.post_event(native)

        self.assertEqual((status, body["status"]), (202, "processed"))

    def test_native_event_of_other_realm_is_ignored(self) -> None:
        native = {"id": "k-1", "time": 1, "type": "VERIFY_EMAIL", "realmId": "baska-realm-kimligi", "userId": SUBJECT}

        status, body = self.post_event(native)

        self.assertEqual((status, body["status"]), (202, "ignored"))
        self.assertEqual(self.downstream_writes(), [])

    def test_realm_name_in_realm_id_field_is_not_trusted(self) -> None:
        # The realm name is `platform`. A name in the id field does not identify this realm.
        native = {"id": "k-1", "time": 1, "type": "VERIFY_EMAIL", "realmId": "platform", "userId": SUBJECT}

        status, body = self.post_event(native)

        self.assertEqual((status, body["status"]), (202, "ignored"))

    def test_membership_create_without_user_is_ignored(self) -> None:
        # Keycloak 26.8.2 omits the user from membership-add events. The service cannot process them.
        native = {
            "id": "k-9",
            "time": 1,
            "realmId": REALM_ID,
            "operationType": "CREATE",
            "resourceType": "ORGANIZATION_MEMBERSHIP",
            "resourcePath": f"organizations/{ORG_ID}/members",
        }
        ignored = {"status": "ignored", "actions": []}

        self.assertEqual(self.post_event(native), (202, ignored))
        # The preview request returns 200 as specified by the contract.
        self.assertEqual(self.post_event({**native, "id": "k-10"}, dry_run=True), (200, ignored))
        self.assertEqual(self.downstream_writes(), [])


class RawSocketTest(ServerCase):
    """Malformed or slow clients must not stop the server."""

    def raw(self, data: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(data)
            chunks = []
            while chunk := sock.recv(65536):
                chunks.append(chunk)
            return b"".join(chunks)

    def test_garbage_request_line_gets_an_answer(self) -> None:
        reply = self.raw(b"GARBAGE\r\n\r\n")

        self.assertIn(b"400", reply.split(b"\r\n", 1)[0])
        self.assertEqual(self.call("GET", "/healthz")[0], 200)

    def test_stalled_client_does_not_block_the_server(self) -> None:
        stalled = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(stalled.close)
        stalled.sendall(b"POST /v1/events HTTP/1.1\r\nContent-Length: 100\r\n\r\n")

        self.assertEqual(self.call("GET", "/healthz"), (200, {"status": "ok"}))

    def drip(self, data: bytes, stop: threading.Event) -> None:
        # Send one byte every 0.1 seconds. The idle timeout never expires, but the total deadline does.
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
                for index in range(len(data)):
                    if stop.is_set():
                        return
                    sock.sendall(data[index : index + 1])
                    time.sleep(0.1)
        except OSError:
            return  # the server closed the connection, as expected

    def assert_health_answers_despite(self, slow_request: bytes) -> None:
        stop = threading.Event()
        thread = threading.Thread(target=self.drip, args=(slow_request, stop), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(stop.set)
        time.sleep(0.15)  # let the slow client reach the server first
        started = time.monotonic()

        reply = self.call("GET", "/healthz")

        self.assertEqual(reply, (200, {"status": "ok"}))
        # The total deadline is 0.5 seconds. Without it this request would wait more than 10 seconds.
        self.assertLess(time.monotonic() - started, 3.0)

    def test_slow_headers_hit_the_total_deadline(self) -> None:
        self.assert_health_answers_despite(b"POST /v1/events HTTP/1.1\r\n" + b"X-Dolgu: " + b"a" * 200 + b"\r\n\r\n")

    def test_slow_body_hits_the_total_deadline(self) -> None:
        self.assert_health_answers_despite(b"POST /v1/events HTTP/1.1\r\nContent-Length: 200\r\n\r\n" + b"x" * 200)

    def test_deeply_nested_body_is_a_bad_request(self) -> None:
        self.assertEqual(self.post_event_raw(b"[" * 100000 + b"]" * 100000)[0], 413)
        self.assertEqual(self.post_event_raw(b"[" * 30000 + b"]" * 30000), (400, {"error": "bad_request"}))

    def test_bad_content_length_is_rejected(self) -> None:
        for value in (b"-1", b"abc", b"99999999", b"+5", b"1_0"):
            with self.subTest(value=value):
                reply = self.raw(b"POST /v1/events HTTP/1.1\r\nContent-Length: " + value + b"\r\n\r\n")
                self.assertIn(b" 413 ", reply.split(b"\r\n", 1)[0])
        self.assertEqual(self.downstream_writes(), [])


class ServiceTokenTest(ServerCase):
    PROTECTED = (
        ("POST", "/v1/reconcile", b'{"dry_run": true}'),
        ("GET", "/v1/dead-letters", None),
        ("POST", "/v1/dead-letters/replay", b'{"dry_run": true}'),
        ("POST", "/v1/invitations", b'{"email": "a@example.test", "organization_id": "o", "dry_run": true}'),
    )

    def test_missing_token_is_rejected(self) -> None:
        for method, path, body in self.PROTECTED:
            with self.subTest(path=path):
                status, reply = self.call(method, path, body, {"Content-Type": "application/json"})
                self.assertEqual((status, reply), (401, {"error": "unauthorized"}))

    def test_invalid_token_is_rejected(self) -> None:
        for method, path, body in self.PROTECTED:
            with self.subTest(path=path):
                status, reply = self.call(method, path, body, self.bearer("kotu-token"))
                self.assertEqual((status, reply), (401, {"error": "unauthorized"}))
        self.assertEqual(self.downstream_writes() + self.keycloak_writes(), [])

    def test_valid_token_of_unlisted_client_is_forbidden(self) -> None:
        for method, path, body in self.PROTECTED:
            with self.subTest(path=path):
                status, reply = self.call(method, path, body, self.bearer("stranger-token"))
                self.assertEqual((status, reply), (403, {"error": "forbidden"}))

    def test_webhook_signature_does_not_open_protected_endpoints(self) -> None:
        body = b'{"dry_run": true}'
        headers = {"X-Identity-Sync-Timestamp": str(NOW), "X-Identity-Sync-Signature": sign(body, NOW)}

        self.assertEqual(self.call("POST", "/v1/dead-letters/replay", body, headers)[0], 401)

    def test_verifier_crash_is_a_rejection(self) -> None:
        # An unexpected verifier error still rejects the request, for example when the key list cannot be fetched.
        def broken(_token: str) -> dict[str, object]:
            raise RuntimeError("jwks down")

        self.start_server(broken)

        self.assertEqual(self.call("GET", "/v1/dead-letters", None, self.bearer()), (401, {"error": "unauthorized"}))

    def test_request_with_cookie_and_token_is_rejected(self) -> None:
        headers = {**self.bearer(), "Cookie": "sid=abc"}

        self.assertEqual(self.call("GET", "/v1/dead-letters", None, headers)[0], 401)


if __name__ == "__main__":
    unittest.main()
