# SPDX-License-Identifier: MIT
import json
import re
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))
import tenant_load_isolation as trial  # noqa: E402


class WorkerIsolation(unittest.TestCase):
    def run_load(self, mode, request=None):
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            report_path = Path(folder) / "result.json"
            code = trial.main([
                "--first-site", "a.localhost", "--second-site", "b.localhost",
                "--load-type", mode, "--samples", "2", "--concurrency", "1",
                "--result", str(report_path),
            ], request_factory=lambda *_: request)
            report = json.loads(report_path.read_text())
            self.assertEqual(code, int(report["status"] == "fail"))
            return report

    def test_short_job_start_under_long_load(self):
        now = datetime.now(UTC)
        for delay, expected in ((60, "pass"), (150, "fail")):
            long = Mock(started_at=now, ended_at=now + timedelta(seconds=3), is_failed=False)
            short = Mock(enqueued_at=now, started_at=now + timedelta(milliseconds=delay),
                         ended_at=now + timedelta(seconds=1), is_failed=False)
            with patch.object(trial, "enqueue_probe", side_effect=[long, short]) as enqueue:
                report = self.run_load("long")
                self.assertEqual(report["status"], expected)
                self.assertEqual(report["wait_ms"], delay)
                self.assertEqual([c.args for c in enqueue.call_args_list],
                                 [("a.localhost", "long"), ("b.localhost", "short")])

    def test_read_during_private_upload(self):
        for latency, expected in ((80, "pass"), (120, "fail")):
            uploads = []

            def send(site, path, headers, body=None):
                if site == "a.localhost":
                    uploads.append((path, headers, body))
                    time.sleep(0.04)
                    return 200, 40
                time.sleep(0.002)
                return 200, latency if uploads else 20

            report = self.run_load("upload", send)
            self.assertEqual(report["status"], expected)
            path, headers, body = uploads[0]
            self.assertEqual(path, "/api/method/upload_file")
            self.assertIn("multipart/form-data", headers["Content-Type"])
            self.assertIn(b'name="is_private"\r\n\r\n1', body)
            self.assertGreater(len(body), 1024 * 1024)

    def test_failed_upload_cannot_pass_with_fast_reads(self):
        def send(site, path, headers, body=None):
            time.sleep(0.02 if body else 0.001)
            return (413 if body else 200), 10

        report = self.run_load("upload", send)
        self.assertEqual(report["status"], "fail")
        self.assertGreater(report["load"]["errors"], 0)

    def test_short_job_after_load_is_not_a_valid_sample(self):
        now = datetime.now(UTC)
        long = Mock(started_at=now, ended_at=now, is_failed=False)
        short = Mock(enqueued_at=now, started_at=now, ended_at=now, is_failed=False)
        with patch.object(trial, "enqueue_probe", side_effect=[long, short]):
            self.assertEqual(self.run_load("long")["status"], "fail")

    def test_only_long_worker_consumes_tenant_long_queue(self):
        stack = (DEPLOY / "compose/stack.yaml").read_text()
        queues = dict(re.findall(
            r'^  (tenant-[\w-]+):\n(?:(?:    .*|)\n)*?    command: \["bench", "worker", "--queue", "([^"]+)"\]',
            stack, re.M))
        self.assertEqual(queues, {"tenant-worker": "short,default", "tenant-worker-long": "long"})
