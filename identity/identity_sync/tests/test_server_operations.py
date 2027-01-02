# SPDX-License-Identifier: MIT
"""HTTP tests for dead letters, reconcile, list and rate limits, request logs and target errors.

Requests use the real HTTP path (D-6). Shared helpers live in `test_server`.
"""

from __future__ import annotations

import json
import socket

from identity_sync.events import Event

from . import fakes
from .fakes import ORG_ID, SUBJECT, keycloak_user
from .test_server import EVENT, EXECUTE_TOKEN, NOW, OPERATOR_TOKEN, PRESS_TOKEN, PREVIEW_TOKEN, SESSION_TOKEN, ServerCase, fake_verifier


class DeadLetterEndpointTest(ServerCase):
    def test_list_shows_waiting_events(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.post_event()

        status, body = self.call("GET", "/v1/dead-letters", None, self.bearer(OPERATOR_TOKEN))

        self.assertEqual(status, 200)
        (letter,) = body["dead_letters"]
        self.assertEqual(letter["event"]["id"], "e-1")
        self.assertEqual(letter["error"], "tenant.provision tenant1: HTTP 503")
        self.assertEqual((letter["attempts"], letter["state"]), (1, "failed"))



class ReconcileEndpointTest(ServerCase):
    """POST /v1/reconcile: the HTTP side of the `reconcile` command (D-9)."""

    PATH = "/v1/reconcile"
    CLOSED = "closed-1"

    def setUp(self) -> None:
        super().setUp()
        # Drift: CLOSED is disabled in Keycloak but still enabled on Press and on the tenant.
        keycloak, issuer = self.stack.keycloak, self.stack.issuer
        org = {"id": ORG_ID, "name": "tenant1", "alias": "tenant1"}
        keycloak.add_user(keycloak_user(subject=self.CLOSED, email="closed@example.test", enabled=False), [org])
        keycloak.serve_directory()
        self.stack.press.seed_member(issuer, self.CLOSED, "closed@example.test", ORG_ID, api_keys=1)
        self.stack.tenant.seed_user(issuer, self.CLOSED, "closed@example.test")
        # The user from the base setup is in sync.
        self.stack.press.seed_member(issuer, SUBJECT, "ayse@example.test", ORG_ID)
        self.stack.tenant.seed_user(issuer, SUBJECT, "ayse@example.test")

    def preview(self, token: str = OPERATOR_TOKEN) -> dict[str, object]:
        status, body = self.post_json(self.PATH, {"dry_run": True}, token)
        self.assertEqual(status, 200)
        return body

    def execute(self, digest: object, token: str = OPERATOR_TOKEN, approval_id: str = "onay-m1"):
        return self.post_json(self.PATH, {"dry_run": False, "preview_digest": digest, "approval_id": approval_id}, token)

    def test_operator_gets_the_report_and_nothing_is_written(self) -> None:
        body = self.preview()

        self.assertEqual(body["count"], 2)
        self.assertEqual(
            body["differences"],
            [
                {"target": "press", "subject": self.CLOSED, "kind": "closed_in_keycloak"},
                {"target": "tenant1", "subject": self.CLOSED, "kind": "closed_in_keycloak"},
            ],
        )
        self.assertEqual(
            [p["operation"] for p in body["previews"]],
            ["press.remove_team_member", "tenant.set_enabled", "tenant.revoke_user_installations"],
        )
        self.assertTrue(all(p["destructive"] for p in body["previews"]))
        self.assertRegex(body["preview_digest"], r"^[0-9a-f]{64}$")
        self.assertNotIn("example.test", json.dumps(body))
        self.assertEqual(self.downstream_writes(), [])

    def test_request_must_state_dry_run(self) -> None:
        for payload in ({}, {"dry_run": "true"}, {"dry_run": False}):
            with self.subTest(payload=payload):
                self.assertEqual(self.post_json(self.PATH, payload), (400, {"error": "bad_request"}))
        self.assertEqual(self.downstream_writes(), [])

    def test_agent_cannot_repair(self) -> None:
        digest = self.preview()["preview_digest"]

        self.assertEqual(self.execute(digest, token=PREVIEW_TOKEN), (403, {"error": "forbidden"}))
        self.assertEqual(self.downstream_writes(), [])

    def test_approval_layer_repairs_the_drift(self) -> None:
        issuer = self.stack.issuer
        digest = self.preview()["preview_digest"]

        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, body = self.execute(digest)

        self.assertEqual(status, 200)
        self.assertEqual(
            [(r["operation"], r["target"], r["status"]) for r in body["results"]],
            [
                ("press.remove_team_member", "press", "done"),
                ("tenant.set_enabled", "tenant1", "done"),
                ("tenant.revoke_user_installations", "tenant1", "done"),
            ],
        )
        closed_on_press = self.stack.press.user_of(issuer, self.CLOSED)
        self.assertEqual((closed_on_press["enabled"], closed_on_press["api_keys"]), (False, []))
        self.assertFalse(self.stack.tenant.user_of(issuer, self.CLOSED)["enabled"])
        self.assertTrue(self.stack.tenant.user_of(issuer, SUBJECT)["enabled"])
        audit = "\n".join(logs.output)
        self.assertIn("operation=reconcile", audit)
        self.assertIn("onay-m1", audit)
        self.assertIn("outcome=executed", audit)
        self.assertEqual(self.preview()["count"], 0)

    def test_repair_is_refused_when_the_drift_changed(self) -> None:
        digest = self.preview()["preview_digest"]
        self.stack.keycloak.add_user(keycloak_user(enabled=False), [])
        self.stack.keycloak.serve_directory()

        self.assertEqual(self.execute(digest), (409, {"error": "preview_changed"}))
        self.assertEqual(self.downstream_writes(), [])

    def test_approval_works_once(self) -> None:
        digest = self.preview()["preview_digest"]
        self.assertEqual(self.execute(digest)[0], 200)
        writes = len(self.downstream_writes())

        self.assertEqual(self.execute(self.preview()["preview_digest"]), (409, {"error": "approval_used"}))
        self.assertEqual(len(self.downstream_writes()), writes)

    def test_failed_repair_is_reported_not_hidden(self) -> None:
        digest = self.preview()["preview_digest"]
        self.stack.tenant.on("POST", fakes.TENANT_SET_ENABLED, (403, None))

        status, body = self.execute(digest)

        self.assertEqual(status, 200)
        failed = [r for r in body["results"] if r["status"] == "failed"]
        self.assertEqual([(r["operation"], r["error"]) for r in failed], [("tenant.set_enabled", "tenant.set_enabled tenant1: HTTP 403")])

    def test_unreachable_keycloak_is_an_upstream_failure(self) -> None:
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/organizations", (500, None))

        self.assertEqual(self.post_json(self.PATH, {"dry_run": True}), (502, {"error": "upstream_failed"}))



class ListLimitTest(ServerCase):
    """frappe-python-standartlari.md, P-3: a list that can grow has an explicit limit and a stable order."""

    def queue(self, count: int) -> None:
        store = self.stack.app.store
        for number in range(count):
            failed = Event(id=f"e-{number:03d}", kind="user", type="VERIFY_EMAIL", realm="platform", time=1, user_id=SUBJECT)
            store.add_dead_letter(failed, "tenant.provision tenant1: HTTP 503")

    def ids(self, query: str = "") -> tuple[list[str], object]:
        status, body = self.call("GET", "/v1/dead-letters" + query, None, self.bearer(OPERATOR_TOKEN))
        self.assertEqual(status, 200)
        return [letter["event"]["id"] for letter in body["dead_letters"]], body.get("next_offset")

    def test_dead_letter_list_is_cut_at_the_default_limit(self) -> None:
        self.queue(101)

        ids, next_offset = self.ids()

        self.assertEqual((len(ids), ids[0], next_offset), (100, "e-000", 100))
        self.assertEqual(self.ids("?offset=100"), (["e-100"], None))

    def test_pages_do_not_overlap_and_cover_everything(self) -> None:
        self.queue(7)
        seen: list[str] = []
        offset: object = 0
        while offset is not None:
            ids, offset = self.ids(f"?limit=3&offset={offset}")
            self.assertLessEqual(len(ids), 3)
            seen += ids

        self.assertEqual(seen, [f"e-{number:03d}" for number in range(7)])

    def test_bad_paging_values_are_refused(self) -> None:
        for query in ("?limit=0", "?limit=501", "?limit=abc", "?offset=-1", "?limit=1&limit=2", "?offset=1.5"):
            with self.subTest(query=query):
                status, body = self.call("GET", "/v1/dead-letters" + query, None, self.bearer(OPERATOR_TOKEN))
                self.assertEqual((status, body), (400, {"error": "bad_request"}))

    def test_operation_list_has_the_same_limit(self) -> None:
        store = self.stack.app.store
        for number in range(5):
            store.operation_begin(f"o-{number}", "invite_user", ORG_ID, ["s1"])

        status, body = self.call("GET", "/v1/operations?limit=2", None, self.bearer(OPERATOR_TOKEN))

        self.assertEqual(status, 200)
        self.assertEqual(([o["operation_id"] for o in body["operations"]], body["next_offset"]), (["o-0", "o-1"], 2))
        status, body = self.call("GET", "/v1/operations?limit=2&offset=4", None, self.bearer(OPERATOR_TOKEN))
        self.assertEqual(([o["operation_id"] for o in body["operations"]], body.get("next_offset")), (["o-4"], None))



class RateLimitTest(ServerCase):
    """frappe-python-standartlari.md, G-7: endpoints that need no token limit the number of requests."""

    def setUp(self) -> None:
        super().setUp()
        import dataclasses

        self.stack.app.settings = dataclasses.replace(self.stack.app.settings, rate_limit=5)
        self.start_server(fake_verifier)

    def test_requests_over_the_limit_get_429(self) -> None:
        statuses = [self.call("GET", "/healthz")[0] for _ in range(7)]

        self.assertEqual(statuses, [200] * 5 + [429] * 2)
        self.assertEqual(self.call("GET", "/healthz"), (429, {"error": "rate_limited"}))

    def test_unsigned_events_are_limited_too_and_write_nothing(self) -> None:
        statuses = [self.call("POST", "/v1/events", json.dumps(EVENT).encode("utf-8"))[0] for _ in range(7)]

        self.assertEqual(statuses, [401] * 5 + [429] * 2)
        self.assertEqual(self.downstream_writes(), [])

    def test_limit_opens_again_in_the_next_minute(self) -> None:
        for _ in range(6):
            self.call("GET", "/healthz")
        self.assertEqual(self.call("GET", "/healthz")[0], 429)

        self.now += 61

        self.assertEqual(self.call("GET", "/healthz")[0], 200)

    def test_default_limit_is_generous(self) -> None:
        from identity_sync.config import load_settings

        from .test_config_cli import ConfigTest

        self.assertEqual(load_settings(ConfigTest.ENV).rate_limit, 600)



class RequestLogTest(ServerCase):
    """The request log names the route, never the raw path (frappe-python-standartlari.md, G-15).

    A client may put personal data into a path or a query by mistake. The service refuses
    such a request, and its log must not keep what the client sent.
    """

    PERSONAL = "ayse.ornek@example.test"

    def logged(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, str]:
        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, _reply = self.call(method, path, body, headers)
        return status, "\n".join(logs.output)

    def test_unknown_path_is_logged_under_a_fixed_name(self) -> None:
        for path in (
            f"/v1/users/{self.PERSONAL}",
            f"/{self.PERSONAL}",
            f"/v1/dead-letters/{self.PERSONAL}",
            f"/v1/operations/{self.PERSONAL}/resolve",
        ):
            with self.subTest(path=path):
                status, log = self.logged("GET", path)
                self.assertEqual(status, 404)
                self.assertNotIn(self.PERSONAL, log)
                self.assertNotIn("ayse", log)
                self.assertIn("unknown 404", log)

    def test_query_values_are_not_logged(self) -> None:
        status, log = self.logged("GET", f"/v1/dead-letters?email={self.PERSONAL}", None, self.bearer(OPERATOR_TOKEN))

        self.assertEqual(status, 400)
        self.assertNotIn(self.PERSONAL, log)
        self.assertNotIn("email", log)
        self.assertIn("/v1/dead-letters 400", log)

    def test_id_in_a_known_path_is_logged_as_the_route_template(self) -> None:
        status, log = self.logged("POST", "/v1/operations/onay-gizli-17/resolve", b'{"resolution": "abandoned"}', self.bearer(EXECUTE_TOKEN))

        self.assertEqual(status, 404)
        self.assertNotIn("onay-gizli-17", log)
        self.assertIn("/v1/operations/{operation_id}/resolve 404", log)

    def test_refused_caller_leaves_nothing_it_sent_in_the_log(self) -> None:
        # A preview client may not resolve an operation. It sends a customer number where the
        # operation id belongs. The refusal is logged, the value it sent is not.
        with self.assertLogs("identity_sync", level="INFO") as logs:
            reply = self.call(
                "POST", "/v1/operations/musteri-48213/resolve", b'{"resolution": "abandoned"}', self.bearer(PREVIEW_TOKEN)
            )

        self.assertEqual(reply, (403, {"error": "forbidden"}))
        # The whole log output of the request: one audit line and one request line.
        self.assertEqual(
            logs.output,
            [
                "WARNING:identity_sync:execute operation=resolve_operation azp=ai-agent outcome=forbidden",
                "INFO:identity_sync:/v1/operations/{operation_id}/resolve 403",
            ],
        )

    def test_no_refusal_logs_a_value_from_the_request(self) -> None:
        # Every endpoint, called by a listed client without the right, with made-up personal
        # values in the body. None of them may reach the log.
        marker = "musteri-48213"
        bodies = (
            ("/v1/reconcile", {"dry_run": False, "preview_digest": "0" * 64, "approval_id": marker}, PREVIEW_TOKEN),
            ("/v1/dead-letters/replay", {"dry_run": False, "preview_digest": "0" * 64, "approval_id": marker}, PREVIEW_TOKEN),
            ("/v1/invitations", {"email": f"{marker}@example.test", "organization_id": marker, "dry_run": True}, PRESS_TOKEN),
            ("/v1/sessions/revoke", {"sid": marker, "subject": marker}, PREVIEW_TOKEN),
            ("/v1/account-deletions", {"issuer": self.stack.issuer, "subject": marker, "reauthenticated_at": NOW}, PREVIEW_TOKEN),
            (f"/v1/operations/{marker}/resolve", {"resolution": "abandoned"}, PREVIEW_TOKEN),
        )
        for path, body, token in bodies:
            with self.subTest(path=path), self.assertLogs("identity_sync", level="INFO") as logs:
                status, _reply = self.post_json(path, body, token)
                self.assertEqual(status, 403)
            self.assertNotIn(marker, "\n".join(logs.output))

    def test_known_routes_are_logged_by_name_and_status(self) -> None:
        self.assertIn("/healthz 200", self.logged("GET", "/healthz")[1])
        self.assertIn("/v1/dead-letters 200", self.logged("GET", "/v1/dead-letters", None, self.bearer(OPERATOR_TOKEN))[1])

    def test_failure_logs_name_the_route_too(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.add_session(SUBJECT, "sid-1")
        keycloak.on("DELETE", f"{keycloak.admin}/sessions/sid-1", (500, None))
        body = json.dumps({"sid": "sid-1", "subject": SUBJECT}).encode()

        status, log = self.logged("POST", f"/v1/sessions/revoke?who={self.PERSONAL}", body, self.bearer(SESSION_TOKEN))

        self.assertEqual(status, 502)
        self.assertIn("upstream failed on /v1/sessions/revoke", log)
        self.assertNotIn(self.PERSONAL, log)

    def test_wrong_method_on_a_known_route_is_logged_by_name(self) -> None:
        status, log = self.logged("DELETE", f"/v1/dead-letters?x={self.PERSONAL}")

        self.assertEqual(status, 405)
        self.assertIn("/v1/dead-letters 405", log)
        self.assertNotIn(self.PERSONAL, log)

    def test_broken_request_line_is_not_logged(self) -> None:
        import socket

        with self.assertLogs("identity_sync", level="INFO") as logs:
            with socket.create_connection(self.httpd.server_address, timeout=5) as raw:
                raw.sendall(f"BOGUS {self.PERSONAL} and more words HTTP/9.9\r\n\r\n".encode("ascii"))
                raw.recv(4096)
            self.call("GET", "/healthz")  # makes sure the first request was handled and logged
        log = "\n".join(logs.output)

        self.assertNotIn(self.PERSONAL, log)
        self.assertNotIn("ayse", log)



class TargetErrorValueTest(ServerCase):
    """A value a target puts into its error reply never reaches the log, a reply or the store.

    The target's error name (`exc_type`) is free text chosen by the target. A plain word passes
    any shape check, and it may be a customer code. The service keeps the HTTP status and, only
    for the names in its own fixed list, the name.
    """

    MARKER = "MUSTERI48213"

    def everything(self, logs) -> str:
        store = "\n".join(self.stack.app.store._db.iterdump())
        _status, queue = self.call("GET", "/v1/dead-letters", None, self.bearer(OPERATOR_TOKEN))
        return "\n".join(logs.output) + store + json.dumps(queue)

    def test_unknown_error_name_from_keycloak_is_dropped(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.add_session(SUBJECT, "sid-1")
        keycloak.on("DELETE", f"{keycloak.admin}/sessions/sid-1", (500, {"exc_type": self.MARKER, "message": self.MARKER}))
        body = {"sid": "sid-1", "subject": SUBJECT}

        with self.assertLogs("identity_sync", level="INFO") as logs:
            reply = self.post_json("/v1/sessions/revoke", body, SESSION_TOKEN)
            text = self.everything(logs)

        self.assertEqual(reply, (502, {"error": "upstream_failed"}))
        self.assertNotIn(self.MARKER, text)
        self.assertIn("upstream failed on /v1/sessions/revoke: HTTP 500", text)

    def test_unknown_error_name_from_a_tenant_is_dropped_everywhere(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (409, {"exc_type": self.MARKER, "exception": self.MARKER}))

        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, reply = self.post_event()
            text = self.everything(logs) + json.dumps(reply)

        self.assertEqual((status, reply["status"]), (202, "dead_lettered"))
        self.assertNotIn(self.MARKER, text)
        (letter,) = self.stack.app.store.dead_letters()
        self.assertIn("tenant.provision tenant1: HTTP 409", letter.error)

    def test_known_error_name_is_kept_for_the_operator(self) -> None:
        # A name from the target contracts tells the operator what to fix. It is from a fixed list.
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (409, {"exc_type": "EmailMismatch"}))

        self.post_event()

        (letter,) = self.stack.app.store.dead_letters()
        self.assertIn("HTTP 409 EmailMismatch", letter.error)

    def test_only_listed_names_are_ever_kept(self) -> None:
        from identity_sync.httpjson import KNOWN_ERROR_CODES, HttpError

        self.assertIn("IdentityNotFound", KNOWN_ERROR_CODES)
        self.assertEqual(str(HttpError(409, "EmailMismatch")), "HTTP 409 EmailMismatch")
        for name in (self.MARKER, "Musteri48213", "emailmismatch", "EmailMismatch2", ""):
            with self.subTest(name=name):
                error = HttpError(409, name)
                self.assertEqual((error.code, str(error)), (None, "HTTP 409"))
