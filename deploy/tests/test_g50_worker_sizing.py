"""G-50 worker, scheduler and queue starting values (review finding F4).

The live setup path is docs/handoff/g50-worker-sizing.md: DevOps copies the values of
dev/worker_sizing.json into the Release Group, the Bench and common_site_config, and
dev/worker_sizing.py audits what the server holds. These tests read that file and drive that
audit. The expected values come from the G-50 text of issue #323, not from the file.
"""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEV = Path(__file__).resolve().parents[2] / "dev"
SIZING = DEV / "worker_sizing.json"
AUDIT = DEV / "worker_sizing.py"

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
# G-50: "scheduler_tick_interval=60 ve 'workers': {'long': {'timeout': 3000}} + 'reports' kuyruğu".
COMMON = {"scheduler_tick_interval": 60, "workers": {"long": {"timeout": 3000}, "reports": {}}}


def audit(*, release_group=None, bench=None, common=None, worker_class=None):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        args = [sys.executable, "-I", "-B", str(AUDIT)]
        for flag, value in (("--release-group", release_group), ("--bench", bench),
                            ("--common-site-config", common)):
            if value is not None:
                path = root / (flag.strip("-") + ".json")
                path.write_text(json.dumps(value), encoding="utf-8")
                args += [flag, str(path)]
        if worker_class is not None:
            args += ["--gunicorn-worker-class", worker_class]
        return subprocess.run(args, capture_output=True, text=True, check=False)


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
        result = audit(release_group=RELEASE_GROUP, bench=BENCH, common=COMMON, worker_class="gthread")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_release_group_drift_fails(self):
        for key, wrong in (
            ("min_gunicorn_workers", 1), ("max_gunicorn_workers", 12),
            ("min_background_workers", 1), ("max_background_workers", 8),
            ("gunicorn_threads_per_worker", 4),
            ("use_rq_workerpool", 0), ("merge_default_and_short_rq_queues", 0),
        ):
            with self.subTest(key=key):
                result = audit(release_group={**RELEASE_GROUP, key: wrong})
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"release_group: {key} expected {RELEASE_GROUP[key]}, found {wrong}",
                              result.stderr)

    def test_sync_worker_with_two_threads_fails(self):
        result = audit(release_group=RELEASE_GROUP, worker_class="sync")
        self.assertEqual(result.returncode, 1)
        self.assertIn("gunicorn: sync worker switches to gthread", result.stderr)

    def test_bench_autoscaling_off_fails(self):
        result = audit(bench={"auto_scale_workers": 0})
        self.assertEqual(result.returncode, 1)
        self.assertIn("bench: auto_scale_workers expected 1, found 0", result.stderr)

    def test_scheduler_tick_drift_fails(self):
        result = audit(common={**COMMON, "scheduler_tick_interval": 240})
        self.assertEqual(result.returncode, 1)
        self.assertIn("common_site_config: scheduler_tick_interval expected 60, found 240", result.stderr)

    def test_long_queue_timeout_drift_fails(self):
        common = copy.deepcopy(COMMON)
        common["workers"]["long"]["timeout"] = 1500
        result = audit(common=common)
        self.assertEqual(result.returncode, 1)
        self.assertIn("common_site_config: workers.long.timeout expected 3000, found 1500", result.stderr)

    def test_missing_reports_queue_fails(self):
        common = copy.deepcopy(COMMON)
        del common["workers"]["reports"]
        result = audit(common=common)
        self.assertEqual(result.returncode, 1)
        self.assertIn("common_site_config: workers.reports missing", result.stderr)


if __name__ == "__main__":
    unittest.main()
