"""G-50 worker, scheduler and queue starting values (review finding F4).

The live setup path is docs/handoff/g50-worker-sizing.md: DevOps copies the values of
dev/worker_sizing.json into the Release Group, the Bench and common_site_config, and
dev/worker_sizing.py audits what the server holds. These tests read that file and drive that
audit. The expected values come from the G-50 text of issue #323, not from the file.
"""

import contextlib
import copy
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

DEV = Path(__file__).resolve().parents[2] / "dev"
SIZING = DEV / "worker_sizing.json"
_spec = importlib.util.spec_from_file_location("worker_sizing", DEV / "worker_sizing.py")
worker_sizing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(worker_sizing)

# G-50: "Release Group min/max gunicorn 2/8, background 2/6, gunicorn_threads_per_worker=2,
# use_rq_workerpool=1, merge_default_and_short_rq_queues=1".
RELEASE_GROUP = {
    "min_gunicorn_workers": 2,
    "max_gunicorn_workers": 8,
    "min_background_workers": 2,
    "max_background_workers": 6,
    "gunicorn_threads_per_worker": 2,
    "use_rq_workerpool": 1,
    "merge_default_and_short_rq_queues": 1,
}
# G-50: "Bench.auto_scale_workers=1".
BENCH = {"auto_scale_workers": 1}
# G-50: "scheduler_tick_interval=60 and 'workers': {'long': {'timeout': 3000}} + a 'reports' queue".
COMMON = {"scheduler_tick_interval": 60, "workers": {"long": {"timeout": 3000}, "reports": {}}}


def audit(*, release_group=None, bench=None, common=None, worker_class=None):
    """Run the audit's main() in this process and return its exit code and stderr."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        argv = ["worker_sizing.py"]
        for flag, settings in (("--release-group", release_group), ("--bench", bench),
                               ("--common-site-config", common)):
            if settings is not None:
                path = root / (flag.strip("-") + ".json")
                path.write_text(json.dumps(settings), encoding="utf-8")
                argv += [flag, str(path)]
        if worker_class is not None:
            argv += ["--gunicorn-worker-class", worker_class]
        stderr = io.StringIO()
        with mock.patch("sys.argv", argv), contextlib.redirect_stderr(stderr):
            returncode = worker_sizing.main()
        return SimpleNamespace(returncode=returncode, stderr=stderr.getvalue())


class SizingFileTest(unittest.TestCase):
    """The file the handoff copies to the server holds the G-50 starting values."""

    @classmethod
    def setUpClass(cls):
        cls.sizing = json.loads(SIZING.read_text(encoding="utf-8"))

    def test_gunicorn_and_background_bounds(self):
        group = self.sizing["release_group"]
        self.assertEqual((group["min_gunicorn_workers"], group["max_gunicorn_workers"]), (2, 8))
        self.assertEqual((group["min_background_workers"], group["max_background_workers"]), (2, 6))

    def test_gthread_worker_with_two_threads(self):
        # threads only affects gthread; the type and the count are chosen together.
        self.assertEqual(self.sizing["gunicorn_worker_class"], "gthread")
        self.assertEqual(self.sizing["release_group"]["gunicorn_threads_per_worker"], 2)

    def test_worker_pool_and_queue_merging_flags(self):
        group = self.sizing["release_group"]
        self.assertEqual(group["use_rq_workerpool"], 1)
        self.assertEqual(group["merge_default_and_short_rq_queues"], 1)

    def test_release_group_holds_exactly_the_g50_fields(self):
        self.assertEqual(self.sizing["release_group"], RELEASE_GROUP)

    def test_bench_autoscaling(self):
        self.assertEqual(self.sizing["bench"], BENCH)

    def test_scheduler_tick_is_sixty_seconds(self):
        self.assertEqual(self.sizing["common_site_config"]["scheduler_tick_interval"], 60)

    def test_long_queue_timeout(self):
        self.assertEqual(self.sizing["common_site_config"]["workers"]["long"], {"timeout": 3000})

    def test_reports_queue(self):
        self.assertIn("reports", self.sizing["common_site_config"]["workers"])

    def test_dedicated_ai_queue_waits_for_p3(self):
        # G-50: AI jobs get their own queue in P3. The P0 starting values add only long and reports.
        self.assertEqual(set(self.sizing["common_site_config"]["workers"]), {"long", "reports"})
        self.assertEqual(self.sizing["common_site_config"], COMMON)


class SetupAuditTest(unittest.TestCase):
    """The audit accepts the G-50 values on the server and names each value that drifts."""

    def test_accepts_g50_values(self):
        run = audit(release_group=RELEASE_GROUP, bench=BENCH, common=COMMON, worker_class="gthread")
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_release_group_drift_fails(self):
        for key, wrong in (
            ("min_gunicorn_workers", 1), ("max_gunicorn_workers", 12),
            ("min_background_workers", 1), ("max_background_workers", 8),
            ("gunicorn_threads_per_worker", 4),
            ("use_rq_workerpool", 0), ("merge_default_and_short_rq_queues", 0),
        ):
            with self.subTest(key=key):
                run = audit(release_group={**RELEASE_GROUP, key: wrong})
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertIn(f"release_group: {key} expected {RELEASE_GROUP[key]}, found {wrong}",
                              run.stderr)

    def test_sync_worker_with_two_threads_fails(self):
        run = audit(release_group=RELEASE_GROUP, worker_class="sync")
        self.assertEqual(run.returncode, 1)
        self.assertIn("gunicorn: sync worker switches to gthread", run.stderr)

    def test_bench_autoscaling_off_fails(self):
        run = audit(bench={"auto_scale_workers": 0})
        self.assertEqual(run.returncode, 1)
        self.assertIn("bench: auto_scale_workers expected 1, found 0", run.stderr)

    def test_scheduler_tick_drift_fails(self):
        run = audit(common={**COMMON, "scheduler_tick_interval": 240})
        self.assertEqual(run.returncode, 1)
        self.assertIn("common_site_config: scheduler_tick_interval expected 60, found 240", run.stderr)

    def test_long_queue_timeout_drift_fails(self):
        common = copy.deepcopy(COMMON)
        common["workers"]["long"]["timeout"] = 1500
        run = audit(common=common)
        self.assertEqual(run.returncode, 1)
        self.assertIn("common_site_config: workers.long.timeout expected 3000, found 1500", run.stderr)

    def test_missing_reports_queue_fails(self):
        common = copy.deepcopy(COMMON)
        del common["workers"]["reports"]
        run = audit(common=common)
        self.assertEqual(run.returncode, 1)
        self.assertIn("common_site_config: workers.reports missing", run.stderr)


if __name__ == "__main__":
    unittest.main()
