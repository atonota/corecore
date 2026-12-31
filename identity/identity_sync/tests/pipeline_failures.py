# SPDX-License-Identifier: MIT
"""Idempotency, failure and unknown outcome tests of the event pipeline. They load through `test_pipeline`."""

from __future__ import annotations

from . import fakes
from .fakes import SUBJECT, Stack, keycloak_user
from .pipeline_case import PipelineCase, event


class IdempotencyTest(PipelineCase):
    def test_same_event_twice_changes_nothing(self) -> None:
        self.add_member()

        first = self.stack.app.processor.handle(event())
        writes_after_first = len(self.stack.press.writes()) + len(self.stack.tenant.writes())
        second = self.stack.app.processor.handle(event())

        self.assertEqual(first.status, "processed")
        self.assertEqual(second.status, "duplicate")
        self.assertEqual(len(self.stack.press.writes()) + len(self.stack.tenant.writes()), writes_after_first)

    def test_same_change_under_new_id_sends_the_same_requests(self) -> None:
        self.add_member()

        self.stack.app.processor.handle(event(id_="e-1"))
        self.stack.app.processor.handle(event(id_="e-2"))

        first, second = self.stack.tenant.calls("POST", fakes.TENANT_PROVISION)
        self.assertEqual(first.json(), second.json())

    def test_duplicate_clears_leftover_dead_letter(self) -> None:
        # If the process stopped between two writes, the event appears both processed and queued.
        self.add_member()
        self.stack.app.processor.handle(event())
        self.stack.app.store.add_dead_letter(event(), "kalıntı")

        results = self.stack.app.processor.replay_dead_letters()

        self.assertEqual([r.status for _id, r in results], ["duplicate"])
        self.assertEqual(self.stack.app.store.dead_letters(), [])

    def test_expired_token_is_refreshed_once(self) -> None:
        self.add_member()
        seen: list[str] = []

        def provision(req: fakes.Recorded) -> fakes.Reply:
            seen.append(req.headers["authorization"])
            return (401, None) if len(seen) == 1 else fakes.DONE

        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, provision)

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "processed")
        token_calls = self.stack.keycloak.calls("POST", "/realms/platform/protocol/openid-connect/token")
        self.assertEqual(sorted(c.form()["scope"][0] for c in token_calls).count("aud-site-tenant1"), 2)


class FailureTest(PipelineCase):
    def test_failing_tenant_sends_event_to_dead_letters_after_retries(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, {"exc": "down"}))

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "dead_lettered")
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_PROVISION)), 3)
        self.assertEqual(len(self.stack.sleeps), 2)
        # A failed step does not stop the other steps.
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_CHANGE_EMAIL)), 1)
        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual(letter.event, event())
        self.assertEqual(letter.error, "tenant.provision tenant1: HTTP 503")
        self.assertEqual(letter.attempts, 1)

    def test_rejected_request_is_not_retried(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (403, {"exc": "no"}))

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "dead_lettered")
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_PROVISION)), 1)

    def test_dead_letter_does_not_store_personal_data(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (500, {"exc": "ayse@example.test bulunamadı"}))

        self.stack.app.processor.handle(event())

        (letter,) = self.stack.app.store.dead_letters()
        self.assertNotIn("example.test", repr(letter))

    def test_keycloak_failure_goes_to_dead_letters(self) -> None:
        self.stack.keycloak.on("GET", f"{self.stack.keycloak.admin}/users/{SUBJECT}", (500, None))

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "dead_lettered")
        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual(letter.error, "keycloak.read: HTTP 500")

    def test_replay_processes_dead_letter_and_empties_queue(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.stack.app.processor.handle(event())
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, fakes.DONE)

        results = self.stack.app.processor.replay_dead_letters()

        self.assertEqual([(event_id, r.status) for event_id, r in results], [("e-1", "processed")])
        self.assertEqual(self.stack.app.store.dead_letters(), [])
        self.assertEqual(self.stack.app.processor.handle(event()).status, "duplicate")

    def test_replay_keeps_event_that_still_fails(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.stack.app.processor.handle(event())

        results = self.stack.app.processor.replay_dead_letters()

        self.assertEqual([r.status for _id, r in results], ["dead_lettered"])
        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual(letter.attempts, 2)


class UnknownOutcomeTest(PipelineCase):
    """The target confirms success with `{"message": {"status": "done"}}`. Any other result is unknown."""

    UNCLEAR = (
        (202, {"message": {"status": "queued"}}),
        (200, None),
        (200, {"message": {"status": "queued"}}),
        (200, {"message": None}),
        (200, {"exc": "x"}),
        (204, None),
    )

    def test_unclear_reply_is_not_recorded_as_processed(self) -> None:
        for index, reply in enumerate(self.UNCLEAR):
            with self.subTest(reply=reply):
                stack = Stack()
                self.addCleanup(stack.close)
                stack.keycloak.add_user(keycloak_user(), [self.org])
                stack.tenant.on("POST", fakes.TENANT_PROVISION, reply)

                outcome = stack.app.processor.handle(event(id_=f"u-{index}"))

                self.assertEqual(outcome.status, "unknown")
                (letter,) = stack.app.store.dead_letters()
                self.assertEqual(letter.state, "unknown")
                self.assertEqual(letter.error, "tenant.provision tenant1: unknown outcome")
                # An unknown outcome is not retried blindly.
                self.assertEqual(len(stack.tenant.calls("POST", fakes.TENANT_PROVISION)), 1)

    def test_redelivery_of_unknown_event_does_not_repeat_the_write(self) -> None:
        # When an event with an unknown outcome arrives again, the service does not repeat the write. A person decides.
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (202, {"message": {"status": "queued"}}))
        self.stack.app.processor.handle(event())
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, fakes.DONE)
        writes = len(self.stack.press.writes() + self.stack.tenant.writes())

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "unknown")
        self.assertEqual(len(self.stack.press.writes() + self.stack.tenant.writes()), writes)
        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual((letter.state, letter.attempts), ("unknown", 1))

    def test_unclear_transport_results_of_a_write_are_unknown(self) -> None:
        # The request was sent but the reply could not be read. Completion is unknown. Do not retry blindly.
        cases = {
            "html": (200, "<html>vekil sunucu sayfası</html>"),
            "bad-gateway": (502, None),
            "gateway-timeout": (504, None),
        }
        for name, reply in cases.items():
            with self.subTest(case=name):
                stack = Stack()
                self.addCleanup(stack.close)
                stack.keycloak.add_user(keycloak_user(), [self.org])
                stack.tenant.on("POST", fakes.TENANT_PROVISION, reply)

                outcome = stack.app.processor.handle(event(id_=name))

                self.assertEqual(outcome.status, "unknown")
                self.assertEqual(len(stack.tenant.calls("POST", fakes.TENANT_PROVISION)), 1)

    def test_dropped_connection_after_send_is_unknown(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, fakes.DROP)

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "unknown")
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_PROVISION)), 1)

    def test_unreachable_target_is_a_plain_failure(self) -> None:
        # The connection was never established. The request was not sent. This outcome is not unknown.
        import dataclasses

        from identity_sync.app import build_app
        from identity_sync.mapping import Tenant

        closed = fakes.FakeTenant()
        url = closed.url
        closed.close()
        self.add_member()
        settings = dataclasses.replace(
            self.stack.settings, tenants=(Tenant(name="tenant1", base_url=url, organization="tenant1"),)
        )
        app = build_app(settings, sleep=lambda _s: None)
        self.addCleanup(app.close)

        outcome = app.processor.handle(event())

        self.assertEqual(outcome.status, "dead_lettered")
        self.assertEqual(app.store.dead_letters()[0].state, "failed")

    def test_replay_skips_unknown_events_unless_asked(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (202, {"message": {"status": "queued"}}))
        self.stack.app.processor.handle(event())
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, fakes.DONE)
        calls = len(self.stack.tenant.writes())

        skipped = self.stack.app.processor.replay_dead_letters()

        self.assertEqual([(i, r.status) for i, r in skipped], [("e-1", "unknown")])
        self.assertEqual(len(self.stack.tenant.writes()), calls)
        self.assertEqual(len(self.stack.app.store.dead_letters()), 1)

        replayed = self.stack.app.processor.replay_dead_letters(include_unknown=True)

        self.assertEqual([r.status for _i, r in replayed], ["processed"])
        self.assertEqual(self.stack.app.store.dead_letters(), [])

    def test_failure_and_unknown_together_stay_unknown(self) -> None:
        self.add_member()
        self.stack.press.on("POST", fakes.PRESS_ENSURE_TEAM, (403, None))
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (202, None))

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "unknown")
        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual(letter.error, "press.ensure_team press: HTTP 403; tenant.provision tenant1: unknown outcome")
