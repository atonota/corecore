# SPDX-License-Identifier: MIT
"""Account deletion tests of the event pipeline. They load through `test_pipeline`."""

from __future__ import annotations

from identity_sync.events import Event
from identity_sync.pipeline import PreviewChanged

from . import fakes
from .fakes import ORG_ID, SUBJECT, Stack, keycloak_user
from .pipeline_case import PipelineCase, event


class AccountDeletionTest(PipelineCase):
    """The deletion flow (docs/sozlesmeler.md, section 7; PROJE-KAYDI.md, O-27).

    The tenant and Press endpoints for installations and anonymizing are proposals.
    The fakes follow the Target schemas of this service's contract.
    """

    def setUp(self) -> None:
        super().setUp()
        fakes.without_repeat_spacing(self)
        issuer = self.stack.issuer
        self.add_member()
        self.stack.press.seed_member(issuer, SUBJECT, "ayse@example.test", ORG_ID, api_keys=1)
        self.stack.tenant.seed_user(issuer, SUBJECT, "ayse@example.test")
        self.stack.tenant.users["ayse@example.test"].update(first_name="Ayşe", last_name="Örnek")
        self.stack.tenant.installations[(issuer, SUBJECT)] = ["phone-1"]

    def request(self, id_: str = "onay-s1") -> Event:
        return Event(id=id_, kind="request", type="ACCOUNT_DELETION", realm="platform", time=1, user_id=SUBJECT)

    def test_all_five_steps_run_in_order(self) -> None:
        outcome = self.stack.app.processor.handle(self.request())

        self.assertEqual(outcome.status, "processed")
        self.assertEqual(
            outcome.actions,
            (
                "keycloak.disable_user",
                "press.remove_team_member",
                "tenant.set_enabled",
                "tenant.revoke_user_installations",
                "press.anonymize_user",
                "tenant.anonymize_user",
                "keycloak.delete_user",
            ),
        )
        issuer, keycloak = self.stack.issuer, self.stack.keycloak
        self.assertNotIn(SUBJECT, keycloak.users)
        self.assertEqual(keycloak.logged_out, [SUBJECT])
        press_user = self.stack.press.user_of(issuer, SUBJECT)
        self.assertEqual((press_user["enabled"], press_user["api_keys"], press_user["anonymized"]), (False, [], True))
        tenant_user = self.stack.tenant.user_of(issuer, SUBJECT)
        self.assertEqual((tenant_user["enabled"], tenant_user["first_name"], tenant_user["anonymized"]), (False, "", True))
        self.assertNotIn((issuer, SUBJECT), self.stack.tenant.installations)

    def test_keycloak_user_is_disabled_before_it_is_deleted(self) -> None:
        keycloak = self.stack.keycloak

        self.stack.app.processor.handle(self.request())

        writes = [(r.method, r.path.rsplit("/", 2)[-2:]) for r in keycloak.requests if r.method != "GET" and "/admin/" in r.path]
        self.assertEqual(
            writes, [("PUT", ["users", SUBJECT]), ("POST", [SUBJECT, "logout"]), ("DELETE", ["users", SUBJECT])]
        )
        disable = keycloak.calls("PUT", f"{keycloak.admin}/users/{SUBJECT}")[0].json()
        self.assertIs(disable["enabled"], False)
        # The full representation is sent back, so no other field is wiped.
        self.assertEqual(disable["email"], "ayse@example.test")

    def test_record_keeps_no_personal_data_after_the_flow(self) -> None:
        import sqlite3

        self.stack.app.processor.handle(self.request())

        self.assertEqual(self.stack.app.store.dead_letters(), [])
        self.assertTrue(self.stack.app.store.is_processed("onay-s1"))
        dump = "\n".join(self.stack.app.store._db.iterdump())
        self.assertNotIn("example.test", dump)
        self.assertNotIn(SUBJECT, dump)
        self.assertIsInstance(self.stack.app.store._db, sqlite3.Connection)

    STEP_PATHS = (
        ("press", fakes.PRESS_REMOVE_MEMBER, []),
        ("tenant", fakes.TENANT_SET_ENABLED, ["keycloak.disable_user", "press.remove_team_member"]),
        (
            "tenant",
            fakes.TENANT_REVOKE_INSTALLATIONS,
            ["keycloak.disable_user", "press.remove_team_member", "tenant.set_enabled"],
        ),
        (
            "press",
            fakes.PRESS_ANONYMIZE,
            ["keycloak.disable_user", "press.remove_team_member", "tenant.set_enabled", "tenant.revoke_user_installations"],
        ),
    )

    def test_flow_stops_at_the_first_failed_step(self) -> None:
        # docs/sozlesmeler.md, section 7: the steps run in order. A later step never runs before
        # an earlier one is done. For example nothing is anonymized while installations remain.
        for index, (site, path, _done) in enumerate(self.STEP_PATHS):
            with self.subTest(path=path):
                stack = Stack()
                self.addCleanup(stack.close)
                stack.keycloak.add_user(keycloak_user(), [self.org])
                stack.press.seed_member(stack.issuer, SUBJECT, "ayse@example.test", ORG_ID)
                stack.tenant.seed_user(stack.issuer, SUBJECT, "ayse@example.test")
                getattr(stack, site).on("POST", path, (503, None))

                outcome = stack.app.processor.handle(self.request(f"onay-f{index}"))

                self.assertEqual(outcome.status, "dead_lettered")
                later = [later_path for _site, later_path, _d in self.STEP_PATHS[index + 1 :]]
                later += [fakes.TENANT_ANONYMIZE]
                called = [r.path for r in stack.press.writes() + stack.tenant.writes()]
                for later_path in later:
                    self.assertNotIn(later_path, called)
                self.assertIn(SUBJECT, stack.keycloak.users)
                self.assertEqual(stack.keycloak.calls("DELETE", f"{stack.keycloak.admin}/users/{SUBJECT}"), [])

    def test_unknown_outcome_stops_the_flow_too(self) -> None:
        self.stack.press.on("POST", fakes.PRESS_ANONYMIZE, (202, {"message": {"status": "queued"}}))

        outcome = self.stack.app.processor.handle(self.request())

        self.assertEqual(outcome.status, "unknown")
        self.assertIn(SUBJECT, self.stack.keycloak.users)
        self.assertEqual(self.stack.tenant.calls("POST", fakes.TENANT_ANONYMIZE), [])

    def test_retry_continues_from_the_step_that_failed(self) -> None:
        # The last step failed. A retry must not revoke installations or anonymize again.
        keycloak = self.stack.keycloak
        keycloak.on("DELETE", f"{keycloak.admin}/users/{SUBJECT}", (500, None))
        self.assertEqual(self.stack.app.processor.handle(self.request()).status, "dead_lettered")
        before = len(self.stack.press.writes() + self.stack.tenant.writes())
        keycloak.on("DELETE", f"{keycloak.admin}/users/{SUBJECT}", lambda _r: keycloak._delete_user(SUBJECT))

        results = self.stack.app.processor.replay_dead_letters()

        self.assertEqual([(r.status, r.actions) for _i, r in results], [("processed", ("keycloak.delete_user",))])
        self.assertEqual(len(self.stack.press.writes() + self.stack.tenant.writes()), before)
        self.assertNotIn(SUBJECT, keycloak.users)

    def test_retry_preview_shows_only_the_remaining_steps(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        self.stack.app.processor.handle(self.request())

        ((_id, preview),) = self.stack.app.processor.replay_dead_letters(dry_run=True)

        self.assertEqual([p.operation for p in preview.previews], ["tenant.anonymize_user", "keycloak.delete_user"])

    def test_same_request_sent_again_resumes_instead_of_starting_over(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        self.stack.app.processor.handle(self.request())
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, fakes.DONE)
        revokes = len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS))

        again = self.stack.app.processor.handle(self.request())

        self.assertEqual((again.status, again.actions), ("processed", ("tenant.anonymize_user", "keycloak.delete_user")))
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS)), revokes)
        self.assertEqual(self.stack.app.processor.handle(self.request()).status, "duplicate")

    def test_lock_conflict_on_anonymize_is_retried(self) -> None:
        # docs/sozlesmeler.md, section 6: 409 means a lock conflict or timeout. The service retries.
        replies = iter([(409, None), (409, None)])

        def anonymize(_req: fakes.Recorded) -> fakes.Reply:
            return next(replies, fakes.DONE)

        self.stack.press.on("POST", fakes.PRESS_ANONYMIZE, anonymize)

        outcome = self.stack.app.processor.handle(self.request())

        self.assertEqual(outcome.status, "processed")
        self.assertEqual(len(self.stack.press.calls("POST", fakes.PRESS_ANONYMIZE)), 3)

    def test_anonymize_reply_must_follow_the_contract(self) -> None:
        # The old proposed body had no `found` field. It is no longer a success.
        self.stack.press.on("POST", fakes.PRESS_ANONYMIZE, (200, {"message": {"anonymized": True}}))

        self.assertEqual(self.stack.app.processor.handle(self.request()).status, "unknown")

    # --- one job per account (docs/sozlesmeler.md, section 7) ---

    def job(self) -> Event:
        return self.stack.app.processor.account_job(SUBJECT, time=1)

    def target_writes(self) -> int:
        return len(self.stack.press.writes() + self.stack.tenant.writes())

    def test_finished_job_leaves_no_trace_of_the_account_id(self) -> None:
        # An invitation of this user stopped earlier. Its journal row names the user.
        store = self.stack.app.store
        store.operation_begin("o-1", "invite_user", ORG_ID, ["s1"])
        store.operation_subject("o-1", SUBJECT)

        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "processed")

        dump = "\n".join(self.stack.app.store._db.iterdump())
        self.assertNotIn(SUBJECT, dump)

    def test_job_id_is_a_keyed_digest_of_the_account(self) -> None:
        job = self.job()

        self.assertRegex(job.id, r"^del-[0-9a-f]{40}$")
        self.assertNotIn(SUBJECT, job.id)
        self.assertEqual(job.id, self.stack.app.processor.account_job(SUBJECT, time=99).id)
        self.assertNotEqual(job.id, self.stack.app.processor.account_job("someone-else", time=1).id)

    def test_keycloak_delete_event_of_a_finished_job_starts_no_second_job(self) -> None:
        # Step 5 deletes the Keycloak user. The event listener reports that delete.
        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "processed")
        before = self.target_writes()

        outcome = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual(outcome.status, "duplicate")
        self.assertEqual(self.target_writes(), before)
        self.assertEqual(self.stack.app.store.dead_letters(), [])

    def test_delete_event_continues_the_job_press_started(self) -> None:
        # The Press request stopped at step 4. Then an administrator deleted the user in Keycloak.
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "dead_lettered")
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, fakes.DONE)
        self.stack.keycloak.remove_user(SUBJECT)
        revokes = len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS))
        press_calls = len(self.stack.press.writes())

        outcome = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        # Only the step that was left runs. Finished steps are not called again.
        self.assertEqual((outcome.status, outcome.actions), ("processed", ("tenant.anonymize_user",)))
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS)), revokes)
        self.assertEqual(len(self.stack.press.writes()), press_calls)
        self.assertEqual(self.stack.app.store.dead_letters(), [])
        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "duplicate")

    def test_admin_delete_is_queued_as_the_account_job(self) -> None:
        self.stack.keycloak.remove_user(SUBJECT)
        self.stack.press.on("POST", fakes.PRESS_ANONYMIZE, (503, None))

        first = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual(first.status, "dead_lettered")
        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual((letter.event.id, letter.event.kind), (self.job().id, "request"))
        # The listener sends the event again with a new id. It is the same job.
        self.stack.press.on("POST", fakes.PRESS_ANONYMIZE, fakes.DONE)
        revokes = len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS))
        again = Event(id="e-2", kind="admin", type="USER_DELETE", realm="platform", time=2, user_id=SUBJECT)

        second = self.stack.app.processor.handle(again)

        self.assertEqual((second.status, second.actions), ("processed", ("press.anonymize_user", "tenant.anonymize_user")))
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS)), revokes)

    def test_delete_event_that_could_not_be_checked_becomes_the_job_on_replay(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.remove_user(SUBJECT)
        keycloak.on("GET", f"{keycloak.admin}/users/{SUBJECT}", (500, None))
        self.assertEqual(self.stack.app.processor.handle(event("USER_DELETE", "admin")).status, "dead_lettered")
        (letter,) = self.stack.app.store.dead_letters()
        self.assertEqual(letter.event.id, "e-1")
        keycloak.on("GET", f"{keycloak.admin}/users/{SUBJECT}", (404, {"error": "User not found"}))

        ((_id, outcome),) = self.stack.app.processor.replay_dead_letters()

        self.assertEqual(outcome.status, "processed")
        self.assertEqual(self.stack.app.store.dead_letters(), [])
        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "duplicate")

    def flaky_user_read(self, failures: int) -> None:
        """The user read fails `failures` times, then Keycloak says the user is gone."""
        keycloak = self.stack.keycloak
        left = [failures]

        def read(_req: fakes.Recorded) -> fakes.Reply:
            if left[0] > 0:
                left[0] -= 1
                return 500, None
            return 404, {"error": "User not found"}

        keycloak.on("GET", f"{keycloak.admin}/users/{SUBJECT}", read)

    def test_delete_event_after_a_finished_job_needs_no_read(self) -> None:
        # The Press job finished. Its last step caused a delete event, and Keycloak cannot be
        # read. The finished record of the job decides: duplicate, no write, nothing queued.
        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "processed")
        before = self.target_writes()
        self.flaky_user_read(3)

        outcome = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual((outcome.status, outcome.actions), ("duplicate", ()))
        self.assertEqual(self.target_writes(), before)
        self.assertEqual(self.stack.app.store.dead_letters(), [])

    def test_replay_checks_the_queue_before_every_event(self) -> None:
        # The queue holds the deletion job and an older event of the same user. The replay reads
        # the queue once. The job finishes and removes the older event from the database.
        # The loop must ask the database again, and not run the copy it holds in memory.
        # The other guard (the finished-job record) is switched off here to test this one alone.
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        self.stack.app.processor.handle(self.job())
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, fakes.DONE)
        old = Event(id="e-old", kind="user", type="VERIFY_EMAIL", realm="platform", time=1, user_id=SUBJECT)
        self.stack.app.store.add_dead_letter(old, "tenant.provision tenant1: HTTP 503")
        self.stack.press.on("POST", fakes.PRESS_REMOVE_MEMBER, (503, None))
        self.stack.app.processor._account_deleted = lambda _subject: False
        for approved in (True, False):
            with self.subTest(approved=approved):
                results = self.approved_replay() if approved else [
                    (id_, r.status) for id_, r in self.stack.app.processor.replay_dead_letters()
                ]
                if approved:
                    self.assertEqual(results, [(self.job().id, "processed"), ("e-old", "duplicate")])
                self.assertEqual(self.stack.app.store.dead_letters(), [])
                self.assertNotIn(SUBJECT, "\n".join(self.stack.app.store._db.iterdump()))

    def test_recovered_read_never_reruns_steps_of_an_open_job(self) -> None:
        # The Press job stopped at its last step. The delete event comes while the first read
        # fails. It waits and writes nothing. A replay then continues the same job.
        keycloak = self.stack.keycloak
        keycloak.on("DELETE", f"{keycloak.admin}/users/{SUBJECT}", (500, None))
        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "dead_lettered")
        keycloak.remove_user(SUBJECT)
        before = self.target_writes()
        self.flaky_user_read(3)

        outcome = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual((outcome.status, outcome.actions), ("dead_lettered", ()))
        self.assertEqual(self.target_writes(), before)
        self.assertEqual(sorted(letter.event.id for letter in self.stack.app.store.dead_letters()), sorted(["e-1", self.job().id]))

    def test_failed_read_never_plans_a_deletion_under_the_event_id(self) -> None:
        # No job exists yet. The read fails, then recovers within the same call.
        self.stack.keycloak.remove_user(SUBJECT)
        self.flaky_user_read(3)

        outcome = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual(outcome.status, "dead_lettered")
        self.assertEqual(self.target_writes(), 0)

    def test_preview_of_a_queued_delete_event_never_shows_the_account(self) -> None:
        self.stack.keycloak.remove_user(SUBJECT)
        self.flaky_user_read(3)
        self.stack.app.processor.handle(event("USER_DELETE", "admin"))
        for failures in (3, 1, 0):
            with self.subTest(failures=failures):
                self.flaky_user_read(failures)
                ((_id, preview),) = self.stack.app.processor.replay_dead_letters(dry_run=True)
                text = " ".join(f"{p.operation} {p.target} {p.summary}" for p in preview.previews)
                self.assertNotIn(SUBJECT, text)

    # --- an approved replay stays bound to the record it was approved for ---

    def user_reads(self, *answers: str) -> None:
        """Answer the user reads in order: "open", "closed" or "gone". The last answer repeats."""
        keycloak = self.stack.keycloak
        left = list(answers)

        def read(_req: fakes.Recorded) -> fakes.Reply:
            answer = left.pop(0) if len(left) > 1 else left[0]
            if answer == "gone":
                return 404, {"error": "User not found"}
            return 200, keycloak_user(enabled=answer == "open")

        keycloak.on("GET", f"{keycloak.admin}/users/{SUBJECT}", read)

    def approved_replay(self) -> list[tuple[str, str]]:
        from identity_sync.mapping import digest_of
        from identity_sync.pipeline import replay_report

        processor = self.stack.app.processor
        digest = digest_of(replay_report(processor.replay_dead_letters(dry_run=True)), self.stack.app.digest_key)
        return [(id_, outcome.status) for id_, outcome in self.replay_with(digest)]

    def replay_with(self, digest: str):
        return self.stack.app.processor.replay_dead_letters(expected_digest=digest)

    def anonymize_calls(self) -> int:
        press = self.stack.press.calls("POST", fakes.PRESS_ANONYMIZE)
        return len(press) + len(self.stack.tenant.calls("POST", fakes.TENANT_ANONYMIZE))

    def test_approved_close_plan_is_not_recorded_as_the_deletion_job(self) -> None:
        # The queued delete event was previewed while Keycloak still had the user, closed.
        # The human approved "close everywhere". Right after the check Keycloak says the user is
        # gone. The approved plan must stay the event's plan. It must not finish the deletion job.
        self.user_reads("closed")
        self.stack.press.on("POST", fakes.PRESS_REMOVE_MEMBER, (503, None))
        self.assertEqual(self.stack.app.processor.handle(event("USER_DELETE", "admin")).status, "dead_lettered")
        self.stack.press.on("POST", fakes.PRESS_REMOVE_MEMBER, fakes.DONE)
        store, job = self.stack.app.store, self.job()
        # Preview: 2 reads. Check at execution: 2 reads. Every later read says "gone".
        self.user_reads("closed", "closed", "closed", "closed", "gone")

        results = self.approved_replay()

        self.assertEqual(results, [("e-1", "processed")])
        self.assertEqual(self.anonymize_calls(), 0)
        self.assertTrue(store.is_processed("e-1"))
        self.assertFalse(store.is_processed(job.id))
        # The deletion is still open. The next delete event runs it, including the anonymization.
        late = Event(id="e-9", kind="admin", type="USER_DELETE", realm="platform", time=9, user_id=SUBJECT)
        outcome = self.stack.app.processor.handle(late)
        self.assertEqual(outcome.status, "processed")
        self.assertIn("tenant.anonymize_user", outcome.actions)
        self.assertTrue(store.is_processed(job.id))

    def test_approved_deletion_plan_is_recorded_as_the_deletion_job(self) -> None:
        # The other direction. The event is in the queue because Keycloak could not be read.
        # The preview saw the user gone and the human approved the deletion steps. Right after
        # the check a read answers with a user again. The plan must stay the job's plan.
        self.flaky_user_read(99)
        self.assertEqual(self.stack.app.processor.handle(event("USER_DELETE", "admin")).status, "dead_lettered")
        store, job = self.stack.app.store, self.job()
        # Preview: 1 read. Check at execution: 1 read. Every later read answers with a user.
        self.user_reads("gone", "gone", "open")

        results = self.approved_replay()

        self.assertEqual(results, [("e-1", "processed")])
        self.assertEqual(self.anonymize_calls(), 2)
        self.assertTrue(store.is_processed(job.id))
        self.assertFalse(store.is_processed("e-1"))
        self.assertEqual(store.dead_letters(), [])
        # The job is done: the same account's request is a duplicate and writes nothing.
        before = self.target_writes()
        self.assertEqual(self.stack.app.processor.handle(self.job()).status, "duplicate")
        self.assertEqual(self.target_writes(), before)

    def test_approval_is_bound_to_the_record_not_only_to_the_steps(self) -> None:
        # Two events of the same closed user have the same steps. An approval for one is not
        # an approval for the other.
        self.user_reads("closed")
        processor = self.stack.app.processor
        first = event("USER_UPDATE", "admin")
        second = Event(id="e-2", kind="admin", type="USER_UPDATE", realm="platform", time=2, user_id=SUBJECT)
        approved = processor.handle(first, dry_run=True)
        other = processor.handle(second, dry_run=True)
        self.assertEqual(approved.previews, other.previews)
        self.assertNotEqual(approved.plan_digest, other.plan_digest)

        with self.assertRaises(PreviewChanged):
            processor.handle(second, approved_digest=approved.plan_digest)

        self.assertEqual(self.target_writes(), 0)
        self.assertEqual(processor.handle(first, approved_digest=approved.plan_digest).status, "processed")

    def test_changed_keycloak_answer_needs_a_new_preview(self) -> None:
        # The answer changed between the approval and the execution, in both directions.
        from identity_sync.mapping import digest_of
        from identity_sync.pipeline import replay_report

        for first, then in (("closed", "gone"), ("gone", "closed")):
            with self.subTest(first=first, then=then):
                stack = Stack()
                self.addCleanup(stack.close)
                keycloak = stack.keycloak
                path = f"{keycloak.admin}/users/{SUBJECT}"
                keycloak.on("GET", path, (500, None))
                self.assertEqual(stack.app.processor.handle(event("USER_DELETE", "admin")).status, "dead_lettered")
                answers = {"closed": (200, keycloak_user(enabled=False)), "gone": (404, {"error": "User not found"})}
                keycloak.on("GET", path, answers[first])
                preview = stack.app.processor.replay_dead_letters(dry_run=True)
                digest = digest_of(replay_report(preview), stack.app.digest_key)
                keycloak.on("GET", path, answers[then])

                with self.assertRaises(PreviewChanged):
                    stack.app.processor.replay_dead_letters(expected_digest=digest)

                self.assertEqual(stack.press.writes() + stack.tenant.writes(), [])
                self.assertFalse(stack.app.store.is_processed("e-1"))
                self.assertFalse(stack.app.store.is_processed(stack.app.processor.account_job(SUBJECT, time=1).id))
                self.assertEqual([letter.event.id for letter in stack.app.store.dead_letters()], ["e-1"])

    def test_retry_preview_names_the_job_not_the_account(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        self.stack.app.processor.handle(self.job())

        ((_id, preview),) = self.stack.app.processor.replay_dead_letters(dry_run=True)

        text = " ".join(f"{p.operation} {p.target} {p.summary}" for p in preview.previews)
        self.assertNotIn(SUBJECT, text)
        self.assertIn(self.job().id, text)
        (letter,) = self.stack.app.store.dead_letters()
        self.assertNotIn(SUBJECT, letter.error)

    def test_user_that_was_found_but_not_anonymized_is_not_done(self) -> None:
        reply = {"message": {"anonymized": False, "found": True}}
        self.stack.press.on("POST", fakes.PRESS_ANONYMIZE, (200, reply))

        self.assertEqual(self.stack.app.processor.handle(self.request()).status, "unknown")
        self.assertIn(SUBJECT, self.stack.keycloak.users)

    def test_flow_is_repeatable_when_everything_is_already_gone(self) -> None:
        self.stack.app.processor.handle(self.request("onay-s1"))

        again = self.stack.app.processor.handle(self.request("onay-s2"))

        self.assertEqual(again.status, "processed")

    def test_tenant_anonymize_404_stops_deletion(self) -> None:
        self.stack.tenant.on("POST", fakes.TENANT_ANONYMIZE, fakes.frappe_error(404, "IdentityNotFound"))

        outcome = self.stack.app.processor.handle(self.request())

        # O-43: a 404 is not a result. The job stays unknown and the Keycloak account stays.
        self.assertEqual(outcome.status, "unknown")
        self.assertIn(SUBJECT, self.stack.keycloak.users)

    def test_user_unknown_to_the_targets_is_not_an_error(self) -> None:
        # Both targets answer HTTP 200 with found false.
        stack = Stack()
        self.addCleanup(stack.close)
        stack.keycloak.add_user(keycloak_user(), [])

        outcome = stack.app.processor.handle(self.request())

        self.assertEqual(outcome.status, "processed")
        self.assertNotIn(SUBJECT, stack.keycloak.users)

    def test_admin_delete_event_runs_steps_two_to_four(self) -> None:
        # An administrator deleted the user in Keycloak. The event still closes and anonymizes
        # the user on Press and on the tenant. There is no Keycloak write.
        keycloak = self.stack.keycloak
        keycloak.remove_user(SUBJECT)

        outcome = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual(outcome.status, "processed")
        self.assertEqual(
            outcome.actions,
            (
                "press.remove_team_member",
                "tenant.set_enabled",
                "tenant.revoke_user_installations",
                "press.anonymize_user",
                "tenant.anonymize_user",
            ),
        )
        self.assertTrue(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["anonymized"])
        self.assertFalse(self.stack.press.user_of(self.stack.issuer, SUBJECT)["enabled"])
        self.assertEqual([r for r in keycloak.requests if r.method != "GET" and "/admin/" in r.path], [])

    def test_delete_event_while_the_user_still_exists_anonymizes_nothing(self) -> None:
        outcome = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual(outcome.status, "processed")
        self.assertNotIn("tenant.anonymize_user", outcome.actions)
        self.assertNotIn("anonymized", self.stack.tenant.user_of(self.stack.issuer, SUBJECT))

    def test_preview_writes_nothing(self) -> None:
        outcome = self.stack.app.processor.handle(self.request(), dry_run=True)

        self.assertEqual(outcome.status, "preview")
        self.assertEqual(len(outcome.previews), 7)
        self.assertEqual(self.stack.press.writes() + self.stack.tenant.writes(), [])
        self.assertIn(SUBJECT, self.stack.keycloak.users)
        self.assertEqual(self.stack.app.store.dead_letters(), [])
