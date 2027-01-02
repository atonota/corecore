# SPDX-License-Identifier: MIT
"""HTTP tests for session revocation, account deletion and recovery key removal.

Requests use the real HTTP path (D-6). Shared helpers live in `test_server`.
"""

from __future__ import annotations

import json
import time

from . import fakes, test_server
from .fakes import DONE, ORG_ID, SUBJECT, keycloak_user
from .test_server import EXECUTE_TOKEN, NOW, OPERATOR_TOKEN, OTHER_SITE_TOKEN, PRESS_TOKEN, PREVIEW_TOKEN, SESSION_TOKEN, ServerCase, fake_verifier


class SessionRevokeTest(ServerCase):
    """POST /v1/sessions/revoke (docs/sozlesmeler.md, section 7).

    Two tenants share one Keycloak realm. A tenant may only end the session of a user who is
    a member of its own organization, and only a session that belongs to that user.
    """

    PATH = "/v1/sessions/revoke"
    SID = "55555555-5555-4555-8555-555555555555"
    OTHER_USER = "99999999-9999-4999-8999-999999999999"
    OTHER_SID = "66666666-6666-4666-8666-666666666666"
    two_tenants = True

    def setUp(self) -> None:
        super().setUp()
        keycloak = self.stack.keycloak
        # SUBJECT is a member of kiraci1 (base setup). OTHER_USER is a member of kiraci2 only.
        other_org = {"id": "o-kiraci2", "name": "tenant2", "alias": "tenant2"}
        keycloak.add_user(keycloak_user(subject=self.OTHER_USER, email="ikinci@example.test"), [other_org])
        keycloak.add_session(SUBJECT, self.SID)
        keycloak.add_session(self.OTHER_USER, self.OTHER_SID)

    def revoke(self, payload: object = None, token: str = SESSION_TOKEN) -> tuple[int, object]:
        body = {"sid": self.SID, "subject": SUBJECT} if payload is None else payload
        return self.post_json(self.PATH, body, token)

    def test_tenant_ends_the_session_of_its_own_member(self) -> None:
        with self.assertLogs("identity_sync", level="INFO") as logs:
            reply = self.revoke()

        self.assertEqual(reply, (200, {"sid": self.SID, "revoked": True}))
        self.assertEqual(self.stack.keycloak.sessions[SUBJECT], [])
        self.assertEqual(self.stack.keycloak.sessions[self.OTHER_USER], [self.OTHER_SID])
        audit = "\n".join(logs.output)
        self.assertIn("operation=revoke_session", audit)
        self.assertIn("site-tenant1-service", audit)

    def test_closed_session_also_gets_200(self) -> None:
        # Repeatable: the same request twice gives the same answer.
        self.assertEqual(self.revoke()[0], 200)

        self.assertEqual(self.revoke(), (200, {"sid": self.SID, "revoked": True}))

    def test_other_tenant_cannot_end_the_session(self) -> None:
        # kiraci2 knows the session id and the user id. The user is not a member of kiraci2.
        reply = self.revoke(token=OTHER_SITE_TOKEN)

        self.assertEqual(reply, (403, {"error": "forbidden"}))
        self.assertEqual(self.stack.keycloak.sessions[SUBJECT], [self.SID])

    def test_tenant_cannot_end_a_session_of_another_user_by_naming_its_own_member(self) -> None:
        # kiraci1 sends the session id of kiraci2's user together with its own member's id.
        # The session does not belong to that member, so it is not deleted.
        status, _body = self.revoke({"sid": self.OTHER_SID, "subject": SUBJECT})

        self.assertEqual(status, 200)
        self.assertEqual(self.stack.keycloak.sessions[self.OTHER_USER], [self.OTHER_SID])
        self.assertEqual(self.stack.keycloak.sessions[SUBJECT], [self.SID])

    def test_tenant_cannot_name_a_user_of_another_tenant(self) -> None:
        reply = self.revoke({"sid": self.OTHER_SID, "subject": self.OTHER_USER})

        self.assertEqual(reply, (403, {"error": "forbidden"}))
        self.assertEqual(self.stack.keycloak.sessions[self.OTHER_USER], [self.OTHER_SID])

    def test_unknown_user_is_forbidden(self) -> None:
        self.assertEqual(self.revoke({"sid": self.SID, "subject": "yok-boyle-kullanici"}), (403, {"error": "forbidden"}))
        self.assertEqual(self.stack.keycloak.sessions[SUBJECT], [self.SID])

    def test_site_client_without_a_configured_tenant_is_forbidden(self) -> None:
        # The client is in the session list but no tenant in the settings belongs to it.
        import dataclasses

        self.stack.app.settings = dataclasses.replace(self.stack.app.settings, tenants=self.stack.app.settings.tenants[:1])
        self.start_server(fake_verifier)

        self.assertEqual(self.revoke({"sid": self.OTHER_SID, "subject": self.OTHER_USER}, OTHER_SITE_TOKEN)[0], 403)
        self.assertEqual(self.stack.keycloak.sessions[self.OTHER_USER], [self.OTHER_SID])

    def test_only_a_site_client_may_call(self) -> None:
        for token in (PREVIEW_TOKEN, PRESS_TOKEN, "stranger-token"):
            with self.subTest(token=token):
                self.assertEqual(self.revoke(token=token), (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", self.PATH, b'{"sid": "x", "subject": "y"}')[0], 401)
        self.assertEqual(self.stack.keycloak.sessions[SUBJECT], [self.SID])

    def test_execute_and_session_tokens_are_the_same_tenant_client(self) -> None:
        # docs/sozlesmeler.md, section 7: the execute list and the session list hold the same
        # clients. So the client that ends a session is also the one that executes approved work.
        settings = self.stack.app.settings
        self.assertEqual(settings.execute_azp, settings.session_azp)
        self.assertEqual(fake_verifier(SESSION_TOKEN), fake_verifier(EXECUTE_TOKEN))

    def test_bad_request_bodies(self) -> None:
        good = {"sid": self.SID, "subject": SUBJECT}
        for payload in (
            {},
            {"sid": self.SID},
            {"subject": SUBJECT},
            {**good, "sid": ""},
            {**good, "sid": ".."},
            {**good, "sid": 5},
            {**good, "subject": "a/b"},
            {**good, "user": "x"},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.revoke(payload), (400, {"error": "bad_request"}))
        self.assertEqual(self.keycloak_writes(), [])

    def test_keycloak_failure_is_an_upstream_failure(self) -> None:
        kc = self.stack.keycloak
        kc.on("DELETE", f"{kc.admin}/sessions/{self.SID}", (500, None))

        self.assertEqual(self.revoke(), (502, {"error": "upstream_failed"}))



class AccountDeletionEndpointTest(ServerCase):
    """POST /v1/account-deletions (docs/sozlesmeler.md, section 7; PROJE-KAYDI.md, O-27).

    Only Press calls it, after it re-authenticated the customer in Keycloak.
    """

    PATH = "/v1/account-deletions"

    def setUp(self) -> None:
        super().setUp()
        fakes.without_repeat_spacing(self)
        issuer = self.stack.issuer
        self.stack.press.seed_member(issuer, SUBJECT, "ayse@example.test", ORG_ID, api_keys=1)
        self.stack.tenant.seed_user(issuer, SUBJECT, "ayse@example.test")
        self.stack.tenant.installations[(issuer, SUBJECT)] = ["phone-1"]

    def body(self, **changes: object) -> dict[str, object]:
        return {"issuer": self.stack.issuer, "subject": SUBJECT, "reauthenticated_at": NOW - 10, **changes}

    def request(self, token: str = PRESS_TOKEN, **changes: object) -> tuple[int, object]:
        return self.post_json(self.PATH, self.body(**changes), token)

    def nothing_written(self) -> None:
        self.assertEqual(self.downstream_writes() + self.keycloak_writes(), [])
        self.assertIn(SUBJECT, self.stack.keycloak.users)

    def test_press_request_deletes_the_account(self) -> None:
        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, body = self.request()

        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "processed")
        self.assertEqual(body["actions"][0], "keycloak.disable_user")
        self.assertEqual(body["actions"][-1], "keycloak.delete_user")
        issuer = self.stack.issuer
        self.assertNotIn(SUBJECT, self.stack.keycloak.users)
        self.assertFalse(self.stack.press.user_of(issuer, SUBJECT)["enabled"])
        self.assertTrue(self.stack.tenant.user_of(issuer, SUBJECT)["anonymized"])
        self.assertNotIn((issuer, SUBJECT), self.stack.tenant.installations)
        audit = "\n".join(logs.output)
        self.assertIn("operation=delete_account", audit)
        self.assertIn("press-service", audit)
        self.assertIn("outcome=processed", audit)
        # The log names the request, not the person.
        self.assertNotIn("example.test", audit)
        self.assertNotIn(SUBJECT, audit)

    def test_request_id_does_not_reveal_the_user(self) -> None:
        _status, body = self.request()

        self.assertRegex(body["request_id"], r"^del-[0-9a-f]{40}$")
        self.assertNotIn(SUBJECT, json.dumps(body))

    def test_old_reauthentication_is_refused(self) -> None:
        # Press re-authenticated the customer more than 300 seconds ago.
        for age in (301, 3600):
            with self.subTest(age=age):
                reply = self.request(reauthenticated_at=NOW - age)
                self.assertEqual(reply, (403, {"error": "reauthentication_required"}))
        self.nothing_written()

    def test_reauthentication_at_the_edge_is_accepted(self) -> None:
        self.assertEqual(self.request(reauthenticated_at=NOW - 300)[0], 200)

    def test_reauthentication_from_the_future_is_refused(self) -> None:
        self.assertEqual(self.request(reauthenticated_at=NOW + 120), (403, {"error": "reauthentication_required"}))
        self.nothing_written()

    def test_only_press_may_request_a_deletion(self) -> None:
        for token in (PREVIEW_TOKEN, EXECUTE_TOKEN, SESSION_TOKEN, "stranger-token"):
            with self.subTest(token=token):
                self.assertEqual(self.request(token=token), (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", self.PATH, b"{}")[0], 401)
        self.nothing_written()

    def test_press_cannot_use_the_other_endpoints(self) -> None:
        for method, path, body in test_server.ServiceTokenTest.PROTECTED:
            with self.subTest(path=path):
                self.assertEqual(self.call(method, path, body, self.bearer(PRESS_TOKEN))[0], 403)

    def test_bad_requests(self) -> None:
        for payload in (
            {},
            {"issuer": self.stack.issuer, "subject": SUBJECT},
            self.body(issuer="http://baska.example.test/realms/platform"),
            self.body(subject=".."),
            self.body(subject=5),
            self.body(reauthenticated_at="simdi"),
            self.body(reauthenticated_at=True),
            self.body(reauthenticated_at=1.5),
            self.body(approval_id="onay-1"),
            self.body(dry_run=True),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.post_json(self.PATH, payload, PRESS_TOKEN), (400, {"error": "bad_request"}))
        self.nothing_written()

    def test_same_account_twice_is_one_job(self) -> None:
        first = self.request()[1]

        status, second = self.request(reauthenticated_at=NOW - 5)

        self.assertEqual((status, second["status"]), (200, "duplicate"))
        self.assertEqual(second["request_id"], first["request_id"])

    def test_failed_step_queues_the_request_and_a_resend_resumes_it(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, (503, None))

        status, body = self.request()

        self.assertEqual((status, body["status"]), (200, "dead_lettered"))
        self.assertIn(SUBJECT, self.stack.keycloak.users)
        _status, listing = self.call("GET", "/v1/dead-letters", None, self.bearer(OPERATOR_TOKEN))
        (letter,) = listing["dead_letters"]
        self.assertEqual((letter["event"]["kind"], letter["event"]["type"]), ("request", "ACCOUNT_DELETION"))
        self.assertEqual(letter["event"]["id"], body["request_id"])

        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, DONE)
        revokes = len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS))
        status, body = self.request()

        self.assertEqual((status, body["status"]), (200, "processed"))
        self.assertEqual(body["actions"], ["tenant.anonymize_user", "keycloak.delete_user"])
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS)), revokes)
        self.assertNotIn(SUBJECT, self.stack.keycloak.users)

    def test_queued_job_never_shows_the_account_id_over_http(self) -> None:
        # A preview client can list the queue and preview the retry. It must not learn who it is.
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        _status, body = self.request()
        bearer = self.bearer(OPERATOR_TOKEN)

        _s, listing = self.call("GET", "/v1/dead-letters", None, bearer)
        _s, preview = self.post_json("/v1/dead-letters/replay", {"dry_run": True}, OPERATOR_TOKEN)

        for reply in (listing, preview):
            self.assertNotIn(SUBJECT, json.dumps(reply))
            self.assertIn(body["request_id"], json.dumps(reply))
        operations = [p["operation"] for p in preview["results"][0]["previews"]]
        self.assertEqual(operations, ["tenant.anonymize_user", "keycloak.delete_user"])

    def test_queued_delete_event_preview_hides_the_account_when_reads_differ(self) -> None:
        # The delete event is in the queue because Keycloak could not be read. During the retry
        # preview the first read fails again and a later read says the user is gone.
        keycloak = self.stack.keycloak
        keycloak.remove_user(SUBJECT)
        left = [99]

        def read(_req: fakes.Recorded) -> fakes.Reply:
            if left[0] > 0:
                left[0] -= 1
                return 500, None
            return 404, {"error": "User not found"}

        keycloak.on("GET", f"{keycloak.admin}/users/{SUBJECT}", read)
        deleted = {"id": "e-del-2", "kind": "admin", "type": "USER_DELETE", "realm": "platform", "time": 1, "user_id": SUBJECT}
        status, reply = self.post_event(deleted)
        self.assertEqual((status, reply["status"]), (202, "dead_lettered"))
        self.assertEqual(self.downstream_writes(), [])

        for failures in (3, 1, 0):
            with self.subTest(failures=failures):
                left[0] = failures
                status, preview = self.post_json("/v1/dead-letters/replay", {"dry_run": True}, OPERATOR_TOKEN)
                self.assertEqual(status, 200)
                self.assertNotIn(SUBJECT, json.dumps(preview))
        self.assertEqual(self.downstream_writes(), [])

    def test_keycloak_delete_event_after_the_press_request_is_the_same_job(self) -> None:
        # Both real entry paths in one test: the Press request, then the event its last step causes.
        _status, body = self.request()
        self.assertEqual(body["status"], "processed")
        writes = len(self.downstream_writes())
        deleted = {"id": "e-del-1", "kind": "admin", "type": "USER_DELETE", "realm": "platform", "time": 1, "user_id": SUBJECT}

        status, reply = self.post_event(deleted)

        self.assertEqual((status, reply["status"]), (202, "duplicate"))
        self.assertEqual(len(self.downstream_writes()), writes)

    def test_request_is_on_record_before_the_first_write(self) -> None:
        # The process dies during the first step. The request must not be lost.
        keycloak = self.stack.app.keycloak
        original = keycloak.disable_user

        def die(_subject: str) -> None:
            raise KeyboardInterrupt

        keycloak.disable_user = die
        try:
            self.request()
        except Exception:  # the dropped connection reaches the client as an error
            pass
        keycloak.disable_user = original
        self.start_server(fake_verifier)

        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual(letter.event.type, "ACCOUNT_DELETION")

    def test_deletion_cannot_be_injected_through_the_event_endpoint(self) -> None:
        # The event endpoint takes Keycloak events only.
        forged = {"id": "x-1", "kind": "request", "type": "ACCOUNT_DELETION", "realm": "platform", "time": 1, "user_id": SUBJECT}

        self.assertEqual(self.post_event(forged), (400, {"error": "bad_request"}))
        self.assertIn(SUBJECT, self.stack.keycloak.users)



class RecoveryKeyRemovalEndpointTest(ServerCase):
    """POST /v1/recovery-key-removals (AJA-420, design in AJA-426).

    Press calls it after a reviewer approved a recovery request. The service removes the
    user's strong keys set up before the approval and ends the user's sessions.
    """

    PATH = "/v1/recovery-key-removals"
    REVIEW_ID = "a1b2c3d4e5"
    APPROVED_AT = NOW - 60

    def setUp(self) -> None:
        super().setUp()
        kc = self.stack.keycloak
        self.old_key = kc.add_credential(SUBJECT, "webauthn-passwordless", created=(self.APPROVED_AT - 3600) * 1000)
        self.new_key = kc.add_credential(SUBJECT, "webauthn", created=(self.APPROVED_AT + 10) * 1000)
        self.password = kc.add_credential(SUBJECT, "password", created=1000)

    def body(self, **changes: object) -> dict[str, object]:
        return {
            "issuer": self.stack.issuer,
            "subject": SUBJECT,
            "review_id": self.REVIEW_ID,
            "approved_at": self.APPROVED_AT,
            **changes,
        }

    def request(self, token: str = PRESS_TOKEN, **changes: object) -> tuple[int, object]:
        return self.post_json(self.PATH, self.body(**changes), token)

    def nothing_written(self) -> None:
        self.assertEqual(self.keycloak_writes(), [])
        self.assertEqual(len(self.stack.keycloak.credentials[SUBJECT]), 3)

    def test_press_removes_the_old_keys_and_ends_the_sessions(self) -> None:
        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, body = self.request()

        self.assertEqual((status, body), (200, {"status": "done", "removed": 1}))
        ids = [row["id"] for row in self.stack.keycloak.credentials[SUBJECT]]
        self.assertEqual(ids, [self.new_key, self.password])
        self.assertEqual(self.stack.keycloak.logged_out, [SUBJECT])
        audit = "\n".join(logs.output)
        self.assertIn(
            f"execute operation=remove_recovery_keys azp=press-service request_id={self.REVIEW_ID} outcome=done removed=1",
            audit,
        )
        # The log names the review record, not the person.
        self.assertNotIn(SUBJECT, audit)
        self.assertNotIn("example.test", audit)

    def test_repeated_request_succeeds_and_removes_nothing_more(self) -> None:
        self.request()

        self.assertEqual(self.request(), (200, {"status": "done", "removed": 0}))
        self.assertEqual(len(self.stack.keycloak.credentials[SUBJECT]), 2)

    def test_only_press_may_remove_keys(self) -> None:
        for token in (PREVIEW_TOKEN, EXECUTE_TOKEN, SESSION_TOKEN, OPERATOR_TOKEN, "stranger-token"):
            with self.subTest(token=token):
                self.assertEqual(self.request(token=token), (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", self.PATH, b"{}")[0], 401)
        self.nothing_written()

    def test_bad_requests(self) -> None:
        for payload in (
            {},
            {"issuer": self.stack.issuer, "subject": SUBJECT, "review_id": self.REVIEW_ID},
            self.body(issuer="http://baska.example.test/realms/platform"),
            self.body(subject=".."),
            self.body(subject=5),
            self.body(review_id=""),
            self.body(review_id="../x"),
            self.body(approved_at="dun"),
            self.body(approved_at=True),
            self.body(approved_at=1.5),
            self.body(approved_at=0),
            self.body(approved_at=NOW + 120),
            self.body(dry_run=True),
            self.body(email="ayse@example.test"),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.post_json(self.PATH, payload, PRESS_TOKEN), (400, {"error": "bad_request"}))
        self.nothing_written()

    def test_keycloak_failure_is_an_upstream_error(self) -> None:
        kc = self.stack.keycloak
        kc.on("DELETE", f"{kc.admin}/users/{SUBJECT}/credentials/{self.old_key}", (500, None))

        with self.assertLogs("identity_sync", level="INFO") as logs:
            reply = self.request()

        self.assertEqual(reply, (502, {"error": "upstream_failed"}))
        self.assertEqual(kc.logged_out, [])
        audit = "\n".join(logs.output)
        self.assertIn("operation=remove_recovery_keys", audit)
        self.assertIn("outcome=upstream_failed", audit)
        self.assertNotIn(SUBJECT, audit)

    def test_all_keycloak_calls_share_one_total_deadline(self) -> None:
        # AJA-4335: each Keycloak call has its own timeout, so many slow calls could wait without end.
        # The whole removal waits at most the anonymize timeout, like the account deletion route.
        import dataclasses

        kc = self.stack.keycloak
        second_key = kc.add_credential(SUBJECT, "webauthn", created=(self.APPROVED_AT - 1800) * 1000)

        def slow_delete(_req: object) -> object:
            time.sleep(0.6)
            return kc._delete_credential(SUBJECT, self.old_key)

        kc.on("DELETE", f"{kc.admin}/users/{SUBJECT}/credentials/{self.old_key}", slow_delete)
        self.stack.app.settings = dataclasses.replace(self.stack.app.settings, anonymize_timeout=0.3)
        self.start_server(fake_verifier)  # the handler reads the settings when it starts
        started = time.monotonic()

        with self.assertLogs("identity_sync", level="INFO") as logs:
            reply = self.request()

        self.assertEqual(reply, (502, {"error": "upstream_failed"}))
        # The time ran out during the first delete: no later Keycloak call is made.
        self.assertEqual(kc.calls("DELETE", f"{kc.admin}/users/{SUBJECT}/credentials/{second_key}"), [])
        self.assertEqual(kc.logged_out, [])
        self.assertLess(time.monotonic() - started, 3.0)
        audit = "\n".join(logs.output)
        self.assertIn(f"operation=remove_recovery_keys azp=press-service request_id={self.REVIEW_ID}", audit)
        self.assertIn("outcome=deadline_passed", audit)
        self.assertNotIn(SUBJECT, audit)

    def test_user_missing_in_keycloak_counts_as_done(self) -> None:
        self.stack.keycloak.remove_user(SUBJECT)
        self.stack.keycloak.on("GET", f"{self.stack.keycloak.admin}/users/{SUBJECT}/credentials", (404, None))

        self.assertEqual(self.request(), (200, {"status": "done", "removed": 0}))
