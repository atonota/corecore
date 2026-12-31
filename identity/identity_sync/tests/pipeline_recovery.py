# SPDX-License-Identifier: MIT
"""Approved plan, recovery and preview tests of the event pipeline. They load through `test_pipeline`."""

from __future__ import annotations

import unittest

from identity_sync.events import Event
from identity_sync.pipeline import PreviewChanged

from . import fakes
from .fakes import ORG_ID, SUBJECT, Stack, keycloak_user
from .pipeline_case import PipelineCase, event


class ApprovedPlanTest(PipelineCase):
    """The approval layer approves a plan. The service executes only that plan."""

    def queue_failed(self, id_: str = "e-1") -> None:
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.stack.app.processor.handle(event(id_=id_))
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, fakes.DONE)

    def digest(self) -> str:
        from identity_sync.pipeline import replay_report

        return self.stack.app.digest(replay_report(self.stack.app.processor.replay_dead_letters(dry_run=True)))

    def test_plan_that_became_destructive_after_the_preview_is_refused(self) -> None:
        # The approval showed "prepare the user". The user was disabled before the execution.
        from identity_sync.pipeline import PreviewChanged

        self.add_member()
        self.queue_failed()
        digest = self.digest()
        self.stack.keycloak.add_user(keycloak_user(enabled=False), [self.org])
        writes = len(self.stack.press.writes() + self.stack.tenant.writes())

        with self.assertRaises(PreviewChanged):
            self.stack.app.processor.replay_dead_letters(expected_digest=digest)

        self.assertEqual(len(self.stack.press.writes() + self.stack.tenant.writes()), writes)
        self.assertEqual(self.stack.press.calls("POST", fakes.PRESS_REMOVE_MEMBER), [])
        self.assertEqual(len(self.stack.app.store.dead_letters()), 1)

    def test_execution_writes_the_plan_it_checked_without_reading_again(self) -> None:
        # Between the last check and the write there is no second read. So the written plan
        # is exactly the checked one, even if Keycloak changes in between.
        self.add_member()
        self.queue_failed()
        digest = self.digest()
        keycloak = self.stack.keycloak
        reads = {"count": 0}

        def user_route(_req: fakes.Recorded) -> fakes.Reply:
            reads["count"] += 1
            # Only the first read during the execution sees the approved state.
            return 200, keycloak_user(email="ayse@example.test" if reads["count"] == 1 else "yeni@example.test")

        keycloak.on("GET", f"{keycloak.admin}/users/{SUBJECT}", user_route)

        results = self.stack.app.processor.replay_dead_letters(expected_digest=digest)

        self.assertEqual([r.status for _i, r in results], ["processed"])
        self.assertEqual(reads["count"], 1)
        self.assertEqual(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["email"], "ayse@example.test")

    def test_one_changed_event_refuses_the_whole_request(self) -> None:
        # Two events wait. The plan of the second one changed after the preview.
        # Nothing may be written, not even for the first event.
        from identity_sync.pipeline import PreviewChanged

        other = "99999999-9999-4999-8999-999999999999"
        keycloak = self.stack.keycloak
        self.add_member()
        keycloak.add_user(keycloak_user(subject=other, email="ikinci@example.test"), [self.org])
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.stack.app.processor.handle(event(id_="e-1"))
        second = Event(id="e-2", kind="user", type="VERIFY_EMAIL", realm="platform", time=2, user_id=other)
        self.stack.app.processor.handle(second)
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, fakes.DONE)
        digest = self.digest()
        keycloak.add_user(keycloak_user(subject=other, email="degisti@example.test"), [self.org])
        writes = len(self.stack.press.writes() + self.stack.tenant.writes())

        with self.assertRaises(PreviewChanged):
            self.stack.app.processor.replay_dead_letters(expected_digest=digest)

        self.assertEqual(len(self.stack.press.writes() + self.stack.tenant.writes()), writes)
        self.assertEqual(len(self.stack.app.store.dead_letters()), 2)

    def test_organization_that_appeared_after_the_preview_is_refused(self) -> None:
        # The preview said "create a new organization". Someone created one with that name meanwhile.
        # The member must not be added to that other organization under the old approval.
        from identity_sync.pipeline import PreviewChanged

        keycloak = self.stack.keycloak
        keycloak.add_user(keycloak_user(), [])
        alias = f"t-{SUBJECT}"
        keycloak.on("GET", f"{keycloak.admin}/organizations", (503, None))
        self.stack.app.processor.handle(event())
        keycloak.on("GET", f"{keycloak.admin}/organizations", (200, []))
        digest = self.digest()
        keycloak.on("GET", f"{keycloak.admin}/organizations", (200, [{"id": "o-stranger", "name": alias, "alias": alias}]))

        with self.assertRaises(PreviewChanged):
            self.stack.app.processor.replay_dead_letters(expected_digest=digest)
        self.assertEqual([r for r in keycloak.requests if r.method != "GET" and "/admin/" in r.path], [])

    def test_existing_organization_is_named_by_its_id_in_the_plan(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.add_user(keycloak_user(), [])
        alias = f"t-{SUBJECT}"
        keycloak.on("GET", f"{keycloak.admin}/organizations", (200, [{"id": ORG_ID, "name": alias, "alias": alias}]))

        outcome = self.stack.app.processor.handle(event(), dry_run=True)

        (preview,) = outcome.previews
        self.assertEqual(preview.operation, "keycloak.ensure_organization")
        self.assertIn(ORG_ID, preview.summary)

    def test_event_whose_preview_failed_is_not_executed(self) -> None:
        # The preview could not be generated. The person did not see this event plan.
        # The service does not execute this event even if Keycloak responds during execution.
        self.add_member()
        self.queue_failed()
        keycloak = self.stack.keycloak
        reads = {"count": 0}

        def user_route(_req: fakes.Recorded) -> fakes.Reply:
            reads["count"] += 1
            # First read: the preview shown to the person. Second read: the digest check. Both fail.
            return (403, None) if reads["count"] <= 2 else (200, keycloak_user())

        keycloak.on("GET", f"{keycloak.admin}/users/{SUBJECT}", user_route)
        digest = self.digest()
        writes = len(self.stack.press.writes() + self.stack.tenant.writes())

        results = self.stack.app.processor.replay_dead_letters(expected_digest=digest)

        self.assertEqual([r.status for _i, r in results], ["failed"])
        self.assertEqual(len(self.stack.press.writes() + self.stack.tenant.writes()), writes)
        self.assertEqual(len(self.stack.app.store.dead_letters()), 1)

    def test_follow_up_actions_after_organization_need_a_new_preview(self) -> None:
        # The preview showed only organization creation. It did not include the team action.
        keycloak = self.stack.keycloak
        keycloak.add_user(keycloak_user(), [])
        alias = f"t-{SUBJECT}"
        keycloak.on("GET", f"{keycloak.admin}/organizations", (503, None))
        self.stack.app.processor.handle(event())
        keycloak.on("GET", f"{keycloak.admin}/organizations", (200, []))
        keycloak.on(
            "POST", f"{keycloak.admin}/organizations", (201, None, {"Location": f"{keycloak.url}{keycloak.admin}/organizations/{ORG_ID}"})
        )

        def add_member(_req: fakes.Recorded) -> fakes.Reply:
            keycloak.memberships[SUBJECT] = [{"id": ORG_ID, "name": alias, "alias": alias}]
            return 201, None

        keycloak.on("POST", f"{keycloak.admin}/organizations/{ORG_ID}/members", add_member)

        first = self.stack.app.processor.replay_dead_letters(expected_digest=self.digest())

        self.assertEqual([r.status for _i, r in first], ["dead_lettered"])
        self.assertEqual(self.stack.press.calls("POST", fakes.PRESS_ENSURE_TEAM), [])
        # The new preview shows the team action. Approval allows the work to finish.
        second = self.stack.app.processor.replay_dead_letters(expected_digest=self.digest())
        self.assertEqual([r.status for _i, r in second], ["processed"])
        self.assertEqual(len(self.stack.press.calls("POST", fakes.PRESS_ENSURE_TEAM)), 1)

    def test_changed_field_values_invalidate_the_approval(self) -> None:
        # The preview text stays the same when only the e-mail or the name changes.
        # The digest must still change, because those values are what gets written.
        changes = {"email": "yeni@example.test", "firstName": "Zeynep", "lastName": "Yeni"}
        for index, (field, field_value) in enumerate(changes.items()):
            with self.subTest(field=field):
                stack = Stack()
                self.addCleanup(stack.close)
                stack.keycloak.add_user(keycloak_user(), [self.org])
                stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
                stack.app.processor.handle(event(id_=f"f-{index}"))
                stack.tenant.on("POST", fakes.TENANT_PROVISION, fakes.DONE)
                from identity_sync.pipeline import PreviewChanged, replay_report

                preview = replay_report(stack.app.processor.replay_dead_letters(dry_run=True))
                digest = stack.app.digest(preview)
                stack.keycloak.add_user({**keycloak_user(), field: field_value}, [self.org])
                writes = len(stack.press.writes() + stack.tenant.writes())

                with self.assertRaises(PreviewChanged):
                    stack.app.processor.replay_dead_letters(expected_digest=digest)
                self.assertEqual(len(stack.press.writes() + stack.tenant.writes()), writes)

    def test_preview_report_carries_no_personal_data(self) -> None:
        import json

        from identity_sync.pipeline import replay_report

        self.add_member()
        self.queue_failed()

        report = json.dumps(replay_report(self.stack.app.processor.replay_dead_letters(dry_run=True)), ensure_ascii=False)

        self.assertRegex(report, r'"plan_digest": "[0-9a-f]{64}"')
        for personal in ("example.test", "Ayşe", "Örnek"):
            self.assertNotIn(personal, report)

    def test_approved_replay_runs_the_previewed_plan(self) -> None:
        self.add_member()
        self.queue_failed()

        results = self.stack.app.processor.replay_dead_letters(expected_digest=self.digest())

        self.assertEqual([r.status for _i, r in results], ["processed"])


class DisableDoesNotNeedMembershipTest(PipelineCase):
    """Closing a disabled account must not depend on the membership or organization reads."""

    def test_disabled_user_is_closed_when_membership_read_fails(self) -> None:
        keycloak = self.stack.keycloak
        self.stack.tenant.seed_user(self.stack.issuer, SUBJECT, "ayse@example.test")
        keycloak.add_user(keycloak_user(enabled=False), [self.org])
        keycloak.on("GET", f"{keycloak.admin}/organizations/members/{SUBJECT}/organizations", (500, None))

        outcome = self.stack.app.processor.handle(event("USER_UPDATE", "admin"))

        self.assertEqual(outcome.status, "processed")
        self.assertFalse(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["enabled"])
        self.assertEqual(len(self.stack.press.calls("POST", fakes.PRESS_REMOVE_MEMBER)), 1)

    def test_disabled_user_is_closed_when_organization_read_fails(self) -> None:
        keycloak = self.stack.keycloak
        self.stack.tenant.seed_user(self.stack.issuer, SUBJECT, "ayse@example.test")
        keycloak.add_user(keycloak_user(enabled=False), [self.org])
        keycloak.on("GET", f"{keycloak.admin}/organizations/{ORG_ID}", (500, None))

        outcome = self.stack.app.processor.handle(event("ORGANIZATION_MEMBERSHIP_DELETE", "admin", org=ORG_ID))

        self.assertEqual(outcome.status, "processed")
        self.assertFalse(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["enabled"])

    def test_deleted_user_is_closed_when_organization_read_fails(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.remove_user(SUBJECT)
        keycloak.on("GET", f"{keycloak.admin}/organizations/{ORG_ID}", (500, None))

        outcome = self.stack.app.processor.handle(event("ORGANIZATION_MEMBERSHIP_DELETE", "admin", org=ORG_ID))

        self.assertEqual(outcome.status, "processed")
        self.assertEqual(len(self.stack.press.calls("POST", fakes.PRESS_REMOVE_MEMBER)), 1)


class InterruptedWorkTest(PipelineCase):
    """The process can die at any point. The event record must not be lost or silently repeated."""

    def test_death_after_a_write_leaves_the_event_unknown(self) -> None:
        # A target finished the write. The process died before it recorded the outcome.
        self.add_member()
        processor = self.stack.app.processor
        original = processor._execute

        def execute_then_die(action) -> None:
            original(action)
            raise KeyboardInterrupt

        processor._execute = execute_then_die
        with self.assertRaises(KeyboardInterrupt):
            processor.handle(event())
        processor._execute = original
        writes = len(self.stack.press.writes() + self.stack.tenant.writes())
        self.assertGreater(writes, 0)

        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual(letter.state, "unknown")
        # The same event arrives again. The service does not repeat the write blindly.
        self.assertEqual(processor.handle(event()).status, "unknown")
        self.assertEqual(len(self.stack.press.writes() + self.stack.tenant.writes()), writes)
        # A human checks the target and replays it on purpose.
        replayed = processor.replay_dead_letters(include_unknown=True)
        self.assertEqual([r.status for _i, r in replayed], ["processed"])

    def test_death_before_any_write_keeps_the_event_for_replay(self) -> None:
        # The event was accepted. The process died while it read Keycloak. Nothing was written.
        self.add_member()
        keycloak = self.stack.app.keycloak
        original = keycloak.get_user_snapshot

        def die(_subject: str):
            raise KeyboardInterrupt

        keycloak.get_user_snapshot = die
        with self.assertRaises(KeyboardInterrupt):
            self.stack.app.processor.handle(event())
        keycloak.get_user_snapshot = original

        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual((letter.state, letter.attempts), ("failed", 0))
        self.assertEqual(self.stack.press.writes() + self.stack.tenant.writes(), [])
        replayed = self.stack.app.processor.replay_dead_letters()
        self.assertEqual([r.status for _i, r in replayed], ["processed"])

    def test_failed_event_counts_one_attempt(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))

        self.stack.app.processor.handle(event())

        self.assertEqual(self.stack.app.store.dead_letters()[0].attempts, 1)

    def test_ignored_and_previewed_events_leave_no_record(self) -> None:
        self.add_member()

        self.stack.app.processor.handle(event("LOGIN"))
        self.stack.app.processor.handle(event(), dry_run=True)

        self.assertEqual(self.stack.app.store.dead_letters(), [])


class OrganizationPassTest(PipelineCase):
    def test_event_is_not_processed_when_membership_never_appears(self) -> None:
        # The organization was created but membership cannot be read. The team action did not run. The event is not processed.
        keycloak = self.stack.keycloak
        keycloak.add_user(keycloak_user(), [])
        keycloak.on("GET", f"{keycloak.admin}/organizations", (200, []))
        keycloak.on(
            "POST", f"{keycloak.admin}/organizations", (201, None, {"Location": f"{keycloak.url}{keycloak.admin}/organizations/{ORG_ID}"})
        )
        keycloak.on("POST", f"{keycloak.admin}/organizations/{ORG_ID}/members", (201, None))

        outcome = self.stack.app.processor.handle(event())

        self.assertEqual(outcome.status, "dead_lettered")
        self.assertFalse(self.stack.app.store.is_processed("e-1"))
        # The second pass must not create the organization a second time.
        self.assertEqual(len(keycloak.calls("POST", f"{keycloak.admin}/organizations")), 1)


class CrossProcessTest(unittest.TestCase):
    """The server and `replay-dead-letters` command are separate processes. They open the same store file."""

    def setUp(self) -> None:
        import os
        import tempfile

        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.server_side = Stack(os.path.join(self.dir.name, "db.sqlite3"))
        self.addCleanup(self.server_side.close)
        self.server_side.keycloak.add_user(keycloak_user(), [{"id": ORG_ID, "name": "tenant1", "alias": "tenant1"}])
        # Second process: the same settings and a separate connection.
        from identity_sync.app import build_app

        self.command_side = build_app(self.server_side.settings, sleep=lambda _s: None)
        self.addCleanup(self.command_side.close)

    def test_server_and_replay_do_not_run_the_same_event_twice(self) -> None:
        import threading
        import time

        tenant = self.server_side.tenant
        tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.server_side.app.processor.handle(event())
        entered, release = threading.Event(), threading.Event()

        def slow_provision(_req: fakes.Recorded) -> fakes.Reply:
            entered.set()
            release.wait(5)
            return fakes.DONE

        tenant.on("POST", fakes.TENANT_PROVISION, slow_provision)
        before = len(tenant.calls("POST", fakes.TENANT_PROVISION))
        statuses: dict[str, list[str]] = {}

        def replay() -> None:
            statuses["replay"] = [r.status for _i, r in self.command_side.processor.replay_dead_letters()]

        def deliver() -> None:
            statuses["server"] = [self.server_side.app.processor.handle(event()).status]

        first = threading.Thread(target=replay)
        first.start()
        self.assertTrue(entered.wait(5))
        second = threading.Thread(target=deliver)
        second.start()
        time.sleep(0.3)  # the second process must wait for the lock
        self.assertEqual(len(tenant.calls("POST", fakes.TENANT_PROVISION)) - before, 1)
        release.set()
        first.join(10)
        second.join(10)

        self.assertEqual(statuses, {"replay": ["processed"], "server": ["duplicate"]})
        self.assertEqual(len(tenant.calls("POST", fakes.TENANT_PROVISION)) - before, 1)

    def test_signature_claim_does_not_wait_for_a_running_event(self) -> None:
        import threading
        import time

        tenant = self.server_side.tenant
        entered, release = threading.Event(), threading.Event()

        def slow_provision(_req: fakes.Recorded) -> fakes.Reply:
            entered.set()
            release.wait(5)
            return fakes.DONE

        tenant.on("POST", fakes.TENANT_PROVISION, slow_provision)
        worker = threading.Thread(target=lambda: self.command_side.processor.handle(event()))
        worker.start()
        self.assertTrue(entered.wait(5))
        started = time.monotonic()

        claimed = self.server_side.app.store.claim_signature("abc", now=1.0, expires_at=301.0)

        self.assertTrue(claimed)
        self.assertLess(time.monotonic() - started, 1.0)
        release.set()
        worker.join(10)

    def test_busy_lock_is_reported_and_nothing_is_written(self) -> None:
        import dataclasses
        import threading

        from identity_sync.app import build_app
        from identity_sync.store import Busy

        impatient = build_app(dataclasses.replace(self.server_side.settings, lock_timeout=0.2), sleep=lambda _s: None)
        self.addCleanup(impatient.close)
        tenant = self.server_side.tenant
        entered, release = threading.Event(), threading.Event()

        def slow_provision(_req: fakes.Recorded) -> fakes.Reply:
            entered.set()
            release.wait(5)
            return fakes.DONE

        tenant.on("POST", fakes.TENANT_PROVISION, slow_provision)
        worker = threading.Thread(target=lambda: self.command_side.processor.handle(event(id_="uzun")))
        worker.start()
        self.assertTrue(entered.wait(5))

        with self.assertRaises(Busy):
            impatient.processor.handle(event(id_="bekleyen"))

        release.set()
        worker.join(10)
        self.assertFalse(impatient.store.is_processed("bekleyen"))

    def test_events_of_one_user_are_serialized_across_processes(self) -> None:
        # A process starting with stale enabled state cannot re-enable the user after closure.
        import threading
        import time

        keycloak, tenant = self.server_side.keycloak, self.server_side.tenant
        entered, release = threading.Event(), threading.Event()

        def slow_provision(_req: fakes.Recorded) -> fakes.Reply:
            entered.set()
            release.wait(5)
            return fakes.DONE

        tenant.on("POST", fakes.TENANT_PROVISION, slow_provision)
        enable = threading.Thread(target=lambda: self.server_side.app.processor.handle(event(id_="ac")))
        enable.start()
        self.assertTrue(entered.wait(5))
        keycloak.add_user(keycloak_user(enabled=False), [])
        disable = threading.Thread(target=lambda: self.command_side.processor.handle(event("USER_UPDATE", "admin", "kapat")))
        disable.start()
        time.sleep(0.3)
        self.assertEqual(tenant.calls("POST", fakes.TENANT_SET_ENABLED), [])  # waits for the closure to finish
        release.set()
        enable.join(10)
        disable.join(10)

        # The disable ran after the provision, so the user ends up closed.
        paths = [write.path for write in tenant.writes()]
        self.assertLess(paths.index(fakes.TENANT_PROVISION), paths.index(fakes.TENANT_SET_ENABLED))
        self.assertEqual(tenant.calls("POST", fakes.TENANT_SET_ENABLED)[-1].json()["enabled"], False)
        self.assertFalse(tenant.user_of(self.server_side.issuer, SUBJECT)["enabled"])


class PreviewTest(PipelineCase):
    def test_dry_run_writes_nothing_and_remembers_nothing(self) -> None:
        self.add_member(enabled=False)

        outcome = self.stack.app.processor.handle(event("USER_UPDATE", "admin"), dry_run=True)

        self.assertEqual(outcome.status, "preview")
        self.assertEqual(
            [p.operation for p in outcome.previews],
            ["press.remove_team_member", "tenant.set_enabled", "tenant.revoke_user_installations"],
        )
        self.assertTrue(all(p.destructive for p in outcome.previews))
        self.assertEqual(self.stack.press.writes() + self.stack.tenant.writes(), [])
        self.assertEqual(self.stack.app.processor.handle(event("USER_UPDATE", "admin")).status, "processed")

    def test_replay_dry_run_keeps_queue(self) -> None:
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_PROVISION, (503, None))
        self.stack.app.processor.handle(event())
        calls_before = len(self.stack.tenant.writes())

        results = self.stack.app.processor.replay_dead_letters(dry_run=True)

        self.assertEqual([r.status for _id, r in results], ["preview"])
        self.assertEqual(len(self.stack.tenant.writes()), calls_before)
        self.assertEqual(len(self.stack.app.store.dead_letters()), 1)
