# SPDX-License-Identifier: MIT
"""CC-202: measure recovery time on an isolated trial site.

The drill is called through its CLI entry point (`restore_drill.main`) as well as
through the `RestoreDrill` class that receives its runner and clock services via
its constructor.

CC-202-A ("four minutes against a five-minute target") and CC-202-B ("incomplete
integrity check") run in separate trial workspaces with separate source sites,
separate trial site names, separate clocks and separate result folders.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_restore_drill import FakeBench, restore_drill, source_state  # noqa: E402

START_TIME = datetime(2026, 12, 25, 9, 0, 0, tzinfo=UTC)
FIVE_MINUTES_SECONDS = 300
FOUR_MINUTES_SECONDS = 240

SOURCE_A = "test-cc-202-a.localhost"
TRIAL_A = "restore-drill-cc-202-a.localhost"
DRILL_ID_A = "cc202a01"

SOURCE_B = "test-cc-202-b.localhost"
TRIAL_B = "restore-drill-cc-202-b.localhost"
DRILL_ID_B = "cc202b01"


class StepClock:
    """Deterministic UTC clock service injected into the drill and fake bench."""

    def __init__(self, initial: datetime = START_TIME) -> None:
        self._current = initial

    def __call__(self) -> datetime:
        return self._current

    def advance(self, seconds: int) -> None:
        self._current = self._current + timedelta(seconds=seconds)


class TimedTrialBench(FakeBench):
    """Isolated fake bench for one trial workspace that advances an injected clock."""

    def __init__(
        self,
        clock: StepClock,
        *,
        source_site: str,
        backup_seconds: int = 60,
        create_seconds: int = 60,
        restore_seconds: int = 150,
        attachment_check_seconds: int = 15,
        access_check_seconds: int = 15,
        cleanup_drop_seconds: int = 30,
        skip_attachment_digest: bool = False,
        omit_restored_file_digest: bool = False,
        **options,
    ) -> None:
        super().__init__(**options)
        self._clock = clock
        self.source_site = source_site
        self.sites = {source_site: source_state()}
        self._backup_seconds = backup_seconds
        self._create_seconds = create_seconds
        self._restore_seconds = restore_seconds
        self._attachment_check_seconds = attachment_check_seconds
        self._access_check_seconds = access_check_seconds
        self._cleanup_drop_seconds = cleanup_drop_seconds
        self._skip_attachment_digest = skip_attachment_digest
        self._omit_restored_file_digest = omit_restored_file_digest

    def __call__(self, argv):
        if argv[:1] == ["bench"] and "backup" in argv:
            self._clock.advance(self._backup_seconds)
            return super().__call__(argv)
        if argv[:2] == ["sh", "-c"] and "bench new-site" in argv[2]:
            self._clock.advance(self._create_seconds)
            return super().__call__(argv)
        if argv[:2] == ["sh", "-c"] and " restore " in argv[2]:
            self._clock.advance(self._restore_seconds)
            return super().__call__(argv)
        if argv[:2] == ["sh", "-c"] and argv[2] == restore_drill.FILE_SHA256:
            site = argv[4]
            if site != self.source_site:
                self._clock.advance(self._attachment_check_seconds)
                if self._skip_attachment_digest:
                    return ""
            return super().__call__(argv)
        if (
            argv[:1] == ["bench"]
            and "execute" in argv
            and argv[4] == restore_drill.REQUEST_FILE
            and argv[2] != self.source_site
        ):
            request_args = json.loads(argv[6])
            if request_args["user"].endswith("-reader@example.com"):
                self._clock.advance(self._access_check_seconds)
                if self._omit_restored_file_digest:
                    return json.dumps({"allowed": True}) + "\n"
            return super().__call__(argv)
        if argv[:2] == ["sh", "-c"] and "drop-site" in argv[2]:
            self._clock.advance(self._cleanup_drop_seconds)
            return super().__call__(argv)
        return super().__call__(argv)


def run_cli_drill(
    bench: TimedTrialBench,
    clock: StepClock,
    *,
    trial_site: str,
    drill_id: str,
    target_seconds: int = FIVE_MINUTES_SECONDS,
    workspace_prefix: str = "cc-202-",
):
    with tempfile.TemporaryDirectory(prefix=workspace_prefix) as workspace:
        report_path = Path(workspace) / "drill-report.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            exit_code = restore_drill.main(
                [
                    "--site",
                    bench.source_site,
                    "--target",
                    trial_site,
                    "--recovery-target-seconds",
                    str(target_seconds),
                    "--result",
                    str(report_path),
                ],
                runner=bench,
                now=clock,
                token=drill_id,
            )
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
        return exit_code, report


class TrialSiteRecoveryTimeTests(unittest.TestCase):
    def test_cc_202_a_four_minutes_within_five_minute_target_meets_recovery_goal(self):
        clock_a = StepClock(START_TIME)
        bench_a = TimedTrialBench(
            clock_a,
            source_site=SOURCE_A,
            backup_seconds=60,
            create_seconds=60,
            restore_seconds=150,
            attachment_check_seconds=15,
            access_check_seconds=15,
            cleanup_drop_seconds=30,
        )

        exit_code, report = run_cli_drill(
            bench_a,
            clock_a,
            trial_site=TRIAL_A,
            drill_id=DRILL_ID_A,
            target_seconds=FIVE_MINUTES_SECONDS,
            workspace_prefix="cc-202-a-",
        )

        self.assertEqual(exit_code, 0, report)
        self.assertEqual(report["status"], "pass", restore_drill.evaluate(report))
        self.assertEqual(restore_drill.evaluate(report), [])
        self.assertEqual(report["source_site"], SOURCE_A)
        self.assertEqual(report["drill_site"], TRIAL_A)

        recovery = report["recovery"]
        # Source backup took 60s before trial-site recovery started at 09:01:00.
        self.assertEqual(recovery["started_at"], "2026-12-25T09:01:00+00:00")
        # Trial creation (60s) + restore (150s) + integrity checks (30s) = 240s (4 minutes).
        self.assertEqual(recovery["ready_at"], "2026-12-25T09:05:00+00:00")
        self.assertEqual(recovery["target_seconds"], FIVE_MINUTES_SECONDS)
        self.assertEqual(recovery["elapsed_seconds"], FOUR_MINUTES_SECONDS)
        self.assertEqual(recovery["difference_seconds"], -60)
        self.assertEqual(recovery["remaining_seconds"], 60)
        self.assertTrue(recovery["integrity_verified"])
        self.assertTrue(recovery["target_met"])
        # Cleanup ran after readiness was recorded.
        self.assertEqual(report["finished_at"], "2026-12-25T09:05:30+00:00")
        self.assertEqual(bench_a.sites, {SOURCE_A: source_state()})

    def test_cc_202_b_incomplete_integrity_check_never_reports_premature_success(self):
        for label, options in (
            ("missing_attachment_digest", {"skip_attachment_digest": True}),
            ("missing_restored_file_digest", {"omit_restored_file_digest": True}),
        ):
            with self.subTest(case=label):
                clock_b = StepClock(START_TIME)
                bench_b = TimedTrialBench(
                    clock_b,
                    source_site=SOURCE_B,
                    backup_seconds=60,
                    create_seconds=60,
                    restore_seconds=120,
                    attachment_check_seconds=15,
                    access_check_seconds=15,
                    cleanup_drop_seconds=30,
                    **options,
                )

                exit_code, report = run_cli_drill(
                    bench_b,
                    clock_b,
                    trial_site=TRIAL_B,
                    drill_id=DRILL_ID_B,
                    target_seconds=FIVE_MINUTES_SECONDS,
                    workspace_prefix="cc-202-b-",
                )

                self.assertEqual(exit_code, 1, report)
                self.assertEqual(report["status"], "fail")
                self.assertEqual(report["source_site"], SOURCE_B)
                self.assertEqual(report["drill_site"], TRIAL_B)

                recovery = report["recovery"]
                self.assertEqual(recovery["started_at"], "2026-12-25T09:01:00+00:00")
                self.assertIsNone(recovery["ready_at"])
                self.assertIsNone(recovery["elapsed_seconds"])
                self.assertIsNone(recovery["difference_seconds"])
                self.assertIsNone(recovery["remaining_seconds"])
                self.assertFalse(recovery["integrity_verified"])
                self.assertFalse(recovery["target_met"])
                self.assertTrue(restore_drill.evaluate(report))
                self.assertEqual(bench_b.sites, {SOURCE_B: source_state()})

    def test_cc_202_a_and_b_workspaces_stay_isolated(self):
        clock_a = StepClock(START_TIME)
        bench_a = TimedTrialBench(clock_a, source_site=SOURCE_A)
        clock_b = StepClock(START_TIME + timedelta(hours=2))
        bench_b = TimedTrialBench(clock_b, source_site=SOURCE_B, skip_attachment_digest=True)

        drill_a = restore_drill.RestoreDrill(
            runner=bench_a, clock=clock_a, target_seconds=FIVE_MINUTES_SECONDS
        )
        drill_b = restore_drill.RestoreDrill(
            runner=bench_b, clock=clock_b, target_seconds=FIVE_MINUTES_SECONDS
        )

        report_b = drill_b.run(SOURCE_B, token=DRILL_ID_B, target=TRIAL_B)
        report_a = drill_a.run(SOURCE_A, token=DRILL_ID_A, target=TRIAL_A)

        self.assertEqual(report_b["status"], "fail")
        self.assertFalse(report_b["recovery"]["target_met"])
        self.assertIsNone(report_b["recovery"]["ready_at"])

        self.assertEqual(report_a["status"], "pass")
        self.assertTrue(report_a["recovery"]["target_met"])
        self.assertEqual(report_a["recovery"]["elapsed_seconds"], FOUR_MINUTES_SECONDS)
        self.assertNotIn(SOURCE_B, {call[2] for call in bench_a.calls if call[:2] == ["bench", "--site"]})
        self.assertNotIn(SOURCE_A, {call[2] for call in bench_b.calls if call[:2] == ["bench", "--site"]})

    def test_recovery_exceeding_five_minute_target_fails_even_when_integrity_passes(self):
        clock = StepClock(START_TIME)
        bench = TimedTrialBench(
            clock,
            source_site=SOURCE_A,
            backup_seconds=30,
            create_seconds=90,
            restore_seconds=240,
            attachment_check_seconds=15,
            access_check_seconds=15,
            cleanup_drop_seconds=20,
        )

        exit_code, report = run_cli_drill(
            bench,
            clock,
            trial_site=TRIAL_A,
            drill_id=DRILL_ID_A,
            target_seconds=FIVE_MINUTES_SECONDS,
        )

        self.assertEqual(exit_code, 1)
        self.assertEqual(report["status"], "fail")
        recovery = report["recovery"]
        self.assertEqual(recovery["elapsed_seconds"], 360)
        self.assertEqual(recovery["difference_seconds"], 60)
        self.assertEqual(recovery["remaining_seconds"], -60)
        self.assertTrue(recovery["integrity_verified"])
        self.assertFalse(recovery["target_met"])
        self.assertIn("exceeded target", " ".join(restore_drill.evaluate(report)))

    def test_evaluate_rejects_premature_ready_claim_when_integrity_check_is_missing(self):
        clock = StepClock(START_TIME)
        bench = TimedTrialBench(clock, source_site=SOURCE_A)
        _, report = run_cli_drill(bench, clock, trial_site=TRIAL_A, drill_id=DRILL_ID_A)
        self.assertEqual(report["status"], "pass")

        tampered = json.loads(json.dumps(report))
        tampered["checks"]["attachment"]["restored_sha256"] = None
        problems = " ".join(restore_drill.evaluate(tampered))
        self.assertIn("attachment", problems)
        self.assertIn("premature readiness", problems)

    def test_non_positive_recovery_target_is_refused_before_any_command(self):
        for invalid_target in (0, -30):
            with self.subTest(target_seconds=invalid_target):
                clock = StepClock(START_TIME)
                bench = TimedTrialBench(clock, source_site=SOURCE_A)
                exit_code, report = run_cli_drill(
                    bench,
                    clock,
                    trial_site=TRIAL_A,
                    drill_id=DRILL_ID_A,
                    target_seconds=invalid_target,
                )
                self.assertEqual(exit_code, 2)
                self.assertIsNone(report)
                self.assertEqual(bench.calls, [])


if __name__ == "__main__":
    unittest.main()
