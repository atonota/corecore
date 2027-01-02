# SPDX-License-Identifier: MIT
"""HTTP tests for the approval layer, the operation journal and batch refusal.

Requests use the real HTTP path (D-6). Shared helpers live in `test_server`.
"""

from __future__ import annotations

import json

from . import fakes
from .fakes import DONE, ORG_ID, SUBJECT, keycloak_user
from .test_server import EVENT, OPERATOR_TOKEN, PREVIEW_TOKEN, ServerCase, fake_verifier


class ApprovalLayerTest(ServerCase):
    """AI can only preview. Only the approval layer starts execution (contract, section 10)."""

    def fail_once(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.post_event()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, DONE)

    def fail_twice_more(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.post_event({**EVENT, "id": "e-2"})
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, DONE)

    def preview_replay(self, token: str = OPERATOR_TOKEN) -> dict[str, object]:
        status, body = self.post_json("/v1/dead-letters/replay", {"dry_run": True}, token)
        self.assertEqual(status, 200)
        return body

    def execute_replay(self, digest: object, token: str = OPERATOR_TOKEN, approval_id: object = "onay-1"):
        payload = {"dry_run": False, "preview_digest": digest, "approval_id": approval_id}
        return self.post_json("/v1/dead-letters/replay", payload, token)

    def test_operator_can_read_and_preview(self) -> None:
        self.fail_once()

        self.assertEqual(self.call("GET", "/v1/dead-letters", None, self.bearer(OPERATOR_TOKEN))[0], 200)
        preview = self.preview_replay()

        self.assertEqual(preview["results"][0]["status"], "preview")
        self.assertRegex(preview["preview_digest"], r"^[0-9a-f]{64}$")

    def test_agent_cannot_execute(self) -> None:
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]
        writes = len(self.downstream_writes())

        status, reply = self.execute_replay(digest, token=PREVIEW_TOKEN)

        self.assertEqual((status, reply), (403, {"error": "forbidden"}))
        self.assertEqual(len(self.downstream_writes()), writes)
        self.assertEqual(len(self.stack.app.store.dead_letters()), 1)

    def test_approval_layer_executes_the_previewed_plan(self) -> None:
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]

        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, body = self.execute_replay(digest)

        self.assertEqual(status, 200)
        self.assertEqual(body["results"][0]["status"], "processed")
        self.assertEqual(self.stack.app.store.dead_letters(), [])
        # The operation log contains the caller, approval id, preview digest and outcome.
        audit = "\n".join(logs.output)
        self.assertIn("replay_dead_letters", audit)
        self.assertIn("identity-sync-operator", audit)
        self.assertIn("onay-1", audit)
        self.assertIn(digest, audit)
        self.assertIn("outcome=executed", audit)

    def test_approval_id_works_only_once(self) -> None:
        # An existing user's invitation plan stays the same after the first run.
        # Without single use, the same approval would send the invitation e-mail again.
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users", (200, [keycloak_user(email="davetli@example.test")]))
        kc.on("POST", f"{kc.admin}/organizations/{ORG_ID}/members", (201, None))
        email_path = f"{kc.admin}/users/{SUBJECT}/execute-actions-email"
        kc.on("PUT", email_path, (204, None))
        invitation = {"email": "davetli@example.test", "organization_id": ORG_ID}
        _status, preview = self.post_json("/v1/invitations", {**invitation, "dry_run": True})
        execute = {**invitation, "dry_run": False, "preview_digest": preview["preview_digest"], "approval_id": "onay-9"}

        self.assertEqual(self.post_json("/v1/invitations", execute)[0], 200)
        second = self.post_json("/v1/invitations", execute)

        self.assertEqual(second, (409, {"error": "approval_used"}))
        self.assertEqual(len(kc.calls("PUT", email_path)), 1)

    def test_used_approval_cannot_authorise_another_operation(self) -> None:
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]
        self.assertEqual(self.execute_replay(digest, approval_id="onay-7")[0], 200)
        self.fail_twice_more()
        other_digest = self.preview_replay()["preview_digest"]
        writes = len(self.downstream_writes())

        status, reply = self.execute_replay(other_digest, approval_id="onay-7")

        self.assertEqual((status, reply), (409, {"error": "approval_used"}))
        self.assertEqual(len(self.downstream_writes()), writes)

    def test_approval_is_consumed_even_when_the_plan_changed(self) -> None:
        # A changed plan needs a new preview and a new approval. The old approval is spent.
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]
        self.stack.keycloak.add_user(keycloak_user(enabled=False), [])
        self.assertEqual(self.execute_replay(digest, approval_id="onay-8")[0], 409)
        fresh = self.preview_replay()["preview_digest"]

        self.assertEqual(self.execute_replay(fresh, approval_id="onay-8"), (409, {"error": "approval_used"}))
        self.assertEqual(self.execute_replay(fresh, approval_id="onay-8b")[0], 200)

    def test_refused_client_does_not_consume_the_approval(self) -> None:
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]
        self.assertEqual(self.execute_replay(digest, token=PREVIEW_TOKEN, approval_id="onay-6")[0], 403)

        self.assertEqual(self.execute_replay(digest, approval_id="onay-6")[0], 200)

    def test_changed_email_after_preview_is_refused(self) -> None:
        # Same operations, other field values. The digest covers the values that get written.
        self.fail_once()
        preview = self.preview_replay()
        self.stack.keycloak.add_user(
            keycloak_user(email="yeni@example.test"), [{"id": ORG_ID, "name": "tenant1", "alias": "tenant1"}]
        )
        writes = len(self.downstream_writes())

        status, reply = self.execute_replay(preview["preview_digest"])

        self.assertEqual((status, reply), (409, {"error": "preview_changed"}))
        self.assertEqual(len(self.downstream_writes()), writes)
        self.assertNotIn("example.test", json.dumps(preview))

    def test_refused_execution_is_logged_as_refused(self) -> None:
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]
        self.stack.keycloak.add_user(keycloak_user(enabled=False), [])

        with self.assertLogs("identity_sync", level="INFO") as logs:
            self.execute_replay(digest)
            self.execute_replay(digest, token=PREVIEW_TOKEN)

        audit = "\n".join(logs.output)
        self.assertIn("outcome=preview_changed", audit)
        self.assertIn("outcome=forbidden", audit)
        self.assertNotIn("outcome=executed", audit)

    def test_redelivered_unknown_event_is_not_executed_again(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (202, {"message": {"status": "queued"}}))
        self.post_event()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, DONE)
        writes = len(self.downstream_writes())

        status, body = self.post_event()

        self.assertEqual((status, body["status"]), (202, "unknown"))
        self.assertEqual(len(self.downstream_writes()), writes)

    def test_execution_without_digest_or_approval_is_bad_request(self) -> None:
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]
        for payload in (
            {"dry_run": False},
            {"dry_run": False, "preview_digest": digest},
            {"dry_run": False, "approval_id": "onay-1"},
            {"dry_run": False, "preview_digest": digest, "approval_id": ""},
            {"dry_run": False, "preview_digest": "kisa", "approval_id": "onay-1"},
            {},
        ):
            with self.subTest(payload=payload):
                status, reply = self.post_json("/v1/dead-letters/replay", payload)
                self.assertEqual((status, reply), (400, {"error": "bad_request"}))
        self.assertEqual(len(self.stack.app.store.dead_letters()), 1)

    def test_execution_is_refused_when_plan_changed_after_preview(self) -> None:
        # The person approved a provision-user plan. The user was then disabled. The plan is now destructive.
        self.fail_once()
        digest = self.preview_replay()["preview_digest"]
        self.stack.keycloak.add_user(keycloak_user(enabled=False), [])
        writes = len(self.downstream_writes())

        status, reply = self.execute_replay(digest)

        self.assertEqual((status, reply), (409, {"error": "preview_changed"}))
        self.assertEqual(len(self.downstream_writes()), writes)
        self.assertEqual(len(self.stack.app.store.dead_letters()), 1)

    def test_invitation_preview_then_execute(self) -> None:
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users", (200, []))
        kc.on("POST", f"{kc.admin}/users", (201, None, {"Location": f"{kc.url}{kc.admin}/users/yeni-kullanici"}))
        kc.on("POST", f"{kc.admin}/organizations/{ORG_ID}/members", (201, None))
        kc.on("PUT", f"{kc.admin}/users/yeni-kullanici/execute-actions-email", (204, None))
        invitation = {"email": "davetli@example.test", "first_name": "Deniz", "organization_id": ORG_ID}

        invitation.update(last_name="García", second_last_name="Márquez", pronunciation="Deniz")
        status, preview = self.post_json("/v1/invitations", {**invitation, "dry_run": True}, PREVIEW_TOKEN)
        self.assertEqual(status, 200)
        self.assertIsNone(preview["subject"])
        self.assertEqual(
            [p["operation"] for p in preview["previews"]],
            ["keycloak.create_user", "keycloak.add_organization_member", "keycloak.send_execute_actions_email"],
        )
        self.assertEqual(self.keycloak_writes(), [])

        execute = {**invitation, "dry_run": False, "preview_digest": preview["preview_digest"], "approval_id": "onay-2"}
        self.assertEqual(self.post_json("/v1/invitations", execute, PREVIEW_TOKEN), (403, {"error": "forbidden"}))
        self.assertEqual(self.keycloak_writes(), [])

        status, body = self.post_json("/v1/invitations", execute)
        self.assertEqual((status, body["subject"]), (200, "yeni-kullanici"))
        self.assertEqual(len(self.keycloak_writes()), 3)
        created = self.keycloak_writes()[0].json()
        self.assertEqual(created["lastName"], "García Márquez")
        self.assertNotIn("pronunciation", created)

    def test_invitation_preview_of_an_existing_user_hides_the_keycloak_id(self) -> None:
        # AJA-6408: previews name no Keycloak id. The digest stays the value the approval layer sends.
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users", (200, [keycloak_user(email="davetli@example.test")]))
        kc.on("POST", f"{kc.admin}/organizations/{ORG_ID}/members", (201, None))
        kc.on("PUT", f"{kc.admin}/users/{SUBJECT}/execute-actions-email", (204, None))
        invitation = {"email": "davetli@example.test", "first_name": "Deniz", "organization_id": ORG_ID}

        status, preview = self.post_json("/v1/invitations", {**invitation, "dry_run": True}, PREVIEW_TOKEN)
        self.assertEqual(status, 200)
        for step in preview["previews"]:
            self.assertNotIn(SUBJECT, step["summary"])
            self.assertNotIn(SUBJECT, step["target"])
        _status, again = self.post_json("/v1/invitations", {**invitation, "dry_run": True}, PREVIEW_TOKEN)
        self.assertEqual(again["preview_digest"], preview["preview_digest"])

        execute = {**invitation, "dry_run": False, "preview_digest": preview["preview_digest"], "approval_id": "onay-9"}
        status, body = self.post_json("/v1/invitations", execute)
        self.assertEqual(status, 200)
        for step in body["previews"]:
            self.assertNotIn(SUBJECT, step["summary"])
            self.assertNotIn(SUBJECT, step["target"])
        self.assertEqual(len(self.keycloak_writes()), 2)

    def test_changed_reading_invalidates_invitation(self) -> None:
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users", (200, []))
        invitation = {"email": "person@example.test", "organization_id": ORG_ID, "pronunciation": "Taro"}
        _, preview = self.post_json("/v1/invitations", {**invitation, "dry_run": True})
        execute = {**invitation, "dry_run": False, "pronunciation": "Jiro", "approval_id": "cc-p264"}
        execute["preview_digest"] = preview["preview_digest"]
        self.assertEqual(self.post_json("/v1/invitations", execute), (409, {"error": "preview_changed"}))
        self.assertEqual(self.keycloak_writes(), [])

    def test_invitation_digest_is_bound_to_the_request(self) -> None:
        # The approval of one invitation cannot be used for another person.
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users", (200, []))
        invitation = {"email": "davetli@example.test", "organization_id": ORG_ID}
        _status, preview = self.post_json("/v1/invitations", {**invitation, "dry_run": True})
        other = {**invitation, "email": "baskasi@example.test", "dry_run": False}
        other.update(preview_digest=preview["preview_digest"], approval_id="onay-3")

        self.assertEqual(self.post_json("/v1/invitations", other), (409, {"error": "preview_changed"}))
        self.assertEqual(self.keycloak_writes(), [])

    def test_invitation_into_another_organization_is_refused_before_the_digest(self) -> None:
        # The tenant client asks for an organization that is not its own. The answer is 403,
        # whatever the digest says, and Keycloak is not written.
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users", (200, []))
        kc.add_organization("baska-kurulus", "tenant2")
        invitation = {"email": "davetli@example.test", "organization_id": ORG_ID}
        _status, preview = self.post_json("/v1/invitations", {**invitation, "dry_run": True})
        other = {**invitation, "organization_id": "baska-kurulus", "dry_run": False}
        other.update(preview_digest=preview["preview_digest"], approval_id="onay-4")

        self.assertEqual(self.post_json("/v1/invitations", other), (403, {"error": "forbidden"}))
        preview_request = {"email": "x@example.test", "organization_id": "baska-kurulus", "dry_run": True}
        self.assertEqual(self.post_json("/v1/invitations", preview_request), (403, {"error": "forbidden"}))
        self.assertEqual(self.keycloak_writes(), [])

    def test_invitation_input_is_validated(self) -> None:
        for payload in (
            {"email": "davetli@example.test", "organization_id": ORG_ID},
            {"email": "eposta-degil", "organization_id": ORG_ID, "dry_run": True},
            {"email": "davetli@example.test", "organization_id": "..", "dry_run": True},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.post_json("/v1/invitations", payload)[0], 400)
        self.assertEqual(self.stack.keycloak.requests, [])



class OperationJournalTest(ServerCase):
    """An invitation writes to Keycloak in three steps. Each step is recorded before it runs."""

    INVITATION = {"email": "davetli@example.test", "first_name": "Deniz", "organization_id": ORG_ID}

    def setUp(self) -> None:
        super().setUp()
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users", (200, []))
        kc.on("POST", f"{kc.admin}/users", (201, None, {"Location": f"{kc.url}{kc.admin}/users/yeni-kullanici"}))
        kc.on("POST", f"{kc.admin}/organizations/{ORG_ID}/members", (201, None))
        self.email_path = f"{kc.admin}/users/yeni-kullanici/execute-actions-email"
        kc.on("PUT", self.email_path, (204, None))

    def invite(self, approval_id: str = "onay-d1") -> tuple[int, object]:
        _status, preview = self.post_json("/v1/invitations", {**self.INVITATION, "dry_run": True})
        execute = {**self.INVITATION, "dry_run": False, "preview_digest": preview["preview_digest"]}
        return self.post_json("/v1/invitations", {**execute, "approval_id": approval_id})

    def operations(self, token: str = OPERATOR_TOKEN) -> list[dict[str, object]]:
        status, body = self.call("GET", "/v1/operations", None, self.bearer(token))
        self.assertEqual(status, 200)
        return body["operations"]

    def test_finished_invitation_leaves_no_open_operation(self) -> None:
        self.assertEqual(self.invite()[0], 200)
        self.assertEqual(self.operations(), [])

    def test_approval_and_journal_are_written_together(self) -> None:
        # A crash right after the approval is consumed must leave the operation on record.
        store = self.stack.app.store
        original = self.stack.app.keycloak.invite_user
        calls = {"count": 0}

        def die_on_execute(*args, **kwargs):
            calls["count"] += 1
            if not kwargs.get("dry_run"):
                raise KeyboardInterrupt
            return original(*args, **kwargs)

        self.stack.app.keycloak.invite_user = die_on_execute
        try:
            self.invite("onay-d7")
        except Exception:  # the dropped connection reaches the client as an error
            pass
        self.stack.app.keycloak.invite_user = original
        self.start_server(fake_verifier)

        (operation,) = store.operations()
        self.assertEqual((operation["operation_id"], operation["state"]), ("onay-d7", "unknown"))
        self.assertEqual([step["status"] for step in operation["steps"]], ["pending"] * 3)

    def test_failed_step_is_listed_with_the_state_of_every_step(self) -> None:
        self.stack.keycloak.on("PUT", self.email_path, (500, None))

        self.assertEqual(self.invite()[0], 502)

        (operation,) = self.operations()
        self.assertEqual((operation["operation_id"], operation["operation"]), ("onay-d1", "invite_user"))
        self.assertEqual((operation["state"], operation["subject"]), ("failed", "yeni-kullanici"))
        self.assertEqual(
            [(s["step"], s["status"]) for s in operation["steps"]],
            [
                ("keycloak.create_user", "done"),
                ("keycloak.add_organization_member", "done"),
                ("keycloak.send_execute_actions_email", "failed"),
            ],
        )
        self.assertNotIn("example.test", json.dumps(operation))

    def test_dropped_connection_leaves_the_step_unknown(self) -> None:
        # Keycloak took the e-mail request, then the connection died. Nobody knows if the e-mail went out.
        self.stack.keycloak.on("PUT", self.email_path, fakes.DROP)

        self.assertEqual(self.invite()[0], 502)

        (operation,) = self.operations()
        self.assertEqual(operation["state"], "unknown")
        self.assertEqual(operation["steps"][-1]["status"], "unknown")

    def test_human_resolves_an_open_operation_through_the_approval_layer(self) -> None:
        self.stack.keycloak.on("PUT", self.email_path, (500, None))
        self.invite()
        path = "/v1/operations/onay-d1/resolve"

        self.assertEqual(self.post_json(path, {"resolution": "completed"}, PREVIEW_TOKEN), (403, {"error": "forbidden"}))
        self.assertEqual(len(self.operations()), 1)
        self.assertEqual(self.post_json(path, {"resolution": "belki"}), (400, {"error": "bad_request"}))

        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, body = self.post_json(path, {"resolution": "completed"})

        self.assertEqual((status, body), (200, {"operation_id": "onay-d1", "state": "resolved", "resolution": "completed"}))
        self.assertEqual(self.operations(), [])
        self.assertIn("resolve_operation", "\n".join(logs.output))
        self.assertEqual(self.post_json(path, {"resolution": "completed"}), (404, {"error": "not_found"}))

    def test_unknown_operation_id_is_not_found(self) -> None:
        self.assertEqual(self.post_json("/v1/operations/yok/resolve", {"resolution": "abandoned"}), (404, {"error": "not_found"}))
        self.assertEqual(self.post_json("/v1/operations/../resolve", {"resolution": "abandoned"})[0], 404)

    def test_operations_need_a_service_token(self) -> None:
        self.assertEqual(self.call("GET", "/v1/operations")[0], 401)
        self.assertEqual(self.call("POST", "/v1/operations/onay-d1/resolve", b"{}")[0], 401)



class BatchRefusalTest(ServerCase):
    def test_one_changed_event_gets_409_and_nothing_is_written(self) -> None:
        other = "99999999-9999-4999-8999-999999999999"
        org = {"id": ORG_ID, "name": "tenant1", "alias": "tenant1"}
        self.stack.keycloak.add_user(keycloak_user(subject=other, email="ikinci@example.test"), [org])
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.post_event()
        self.post_event({**EVENT, "id": "e-2", "user_id": other})
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, DONE)
        _status, preview = self.post_json("/v1/dead-letters/replay", {"dry_run": True})
        self.stack.keycloak.add_user(keycloak_user(subject=other, email="degisti@example.test"), [org])
        writes = len(self.downstream_writes())
        execute = {"dry_run": False, "preview_digest": preview["preview_digest"], "approval_id": "onay-t1"}

        self.assertEqual(self.post_json("/v1/dead-letters/replay", execute), (409, {"error": "preview_changed"}))
        self.assertEqual(len(self.downstream_writes()), writes)
        self.assertEqual(len(self.stack.app.store.dead_letters()), 2)
