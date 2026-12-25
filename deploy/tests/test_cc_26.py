# SPDX-License-Identifier: MIT
"""CC-26: the second company's response under a trial load on the first company.

The trial is called the way a developer calls it: through tenant_load_isolation.main.
The local limit is 100 milliseconds. The fake stack answers the second company in 80 ms or
in 120 ms while the first company is under load. Before the load it answers in 30 ms.

CC-26-A: the same query with the same data is measured before and during the load. At 80 ms
the second company's response stays within the limit and the trial passes.
CC-26-B: at 120 ms the measurement is above the limit. The trial fails and the limit stays 100.

The fake stack stands in for the local Frappe sites. One test also runs the real HTTP request
against a stand-in server on 127.0.0.1. No request leaves this machine.
"""

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tenant_load_isolation  # noqa: E402

FIRST = "test-first.localhost"
SECOND = "test-second.localhost"
LIMIT_MS = 100
BEFORE_MS = 30.0


class FakeStack:
    """Two local sites. The second answers slower while the first has a load request in flight."""

    def __init__(self, during_ms):
        self.during_ms = during_ms
        self.lock = threading.Lock()
        self.load_in_flight = 0
        self.calls = []  # (site, path, under_load)
        self.target = None

    def factory(self, host, port):
        self.target = (host, port)
        return self.request

    def request(self, site, path, headers):
        if site == FIRST:
            with self.lock:
                self.load_in_flight += 1
                self.calls.append((site, path, True))
            try:
                time.sleep(0.02)
            finally:
                with self.lock:
                    self.load_in_flight -= 1
            return 200, 15.0
        with self.lock:
            under_load = self.load_in_flight > 0
            self.calls.append((site, path, under_load))
        time.sleep(0.001)
        return 200, self.during_ms if under_load else BEFORE_MS

    def second_queries(self, under_load):
        return [path for site, path, loaded in self.calls if site == SECOND and loaded is under_load]


def call_main(stack, *argv, factory=None):
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "result.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = tenant_load_isolation.main(
                ["--base-url", "http://127.0.0.1:8001", "--first-site", FIRST, "--second-site", SECOND,
                 "--limit-ms", str(LIMIT_MS), "--samples", "20", "--result", str(out), *argv],
                request_factory=factory or stack.factory,
            )
        return code, json.loads(out.read_text()) if out.exists() else None


class SecondCompanyUnderLoadTests(unittest.TestCase):
    def test_cc_26_a_second_company_stays_within_the_limit_under_load(self):
        stack = FakeStack(during_ms=80.0)
        code, report = call_main(stack)
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "pass", report)
        self.assertEqual(stack.target, ("127.0.0.1", 8001))
        self.assertEqual(report["limit_ms"], LIMIT_MS)
        self.assertEqual(report["before"]["p95_ms"], BEFORE_MS)
        self.assertEqual(report["during"]["p95_ms"], 80.0)
        self.assertLessEqual(report["during"]["p95_ms"], report["limit_ms"])
        self.assertGreaterEqual(report["during"]["samples"], 16)
        # The trial load reached the first company and only the first company.
        self.assertGreater(report["load"]["requests"], 0)
        self.assertTrue(any(site == FIRST for site, _path, _loaded in stack.calls))
        # The same query of the second company ran before and during the load.
        before, during = stack.second_queries(False), stack.second_queries(True)
        self.assertTrue(before and during)
        self.assertEqual(set(before), {tenant_load_isolation.DEFAULT_QUERY})
        self.assertEqual(set(during), {tenant_load_isolation.DEFAULT_QUERY})

    def test_cc_26_b_measurement_above_the_limit_fails_and_keeps_the_limit(self):
        stack = FakeStack(during_ms=120.0)
        code, report = call_main(stack)
        self.assertEqual(code, 1, report)
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["limit_ms"], LIMIT_MS)
        self.assertEqual(report["during"]["p95_ms"], 120.0)
        self.assertIn("during: p95 120.0 ms is above the limit of 100.0 ms", report["reasons"])
        # The measurement before the load was within the limit. Only the load step failed.
        self.assertEqual(report["before"]["p95_ms"], BEFORE_MS)
        self.assertEqual(len(report["reasons"]), 1, report["reasons"])

    def test_a_trial_without_load_on_the_first_company_fails(self):
        stack = FakeStack(during_ms=80.0)

        def no_load(host, port):
            def request(site, path, headers):
                if site == FIRST:
                    return None, 1.0
                return stack.request(site, path, headers)
            return request

        code, report = call_main(stack, "--max-load-requests", "1", "--concurrency", "1", factory=no_load)
        self.assertEqual(code, 1)
        self.assertIn("samples ran under load", " ".join(report["reasons"]))

    def test_remote_targets_and_one_site_twice_are_refused(self):
        stack = FakeStack(during_ms=80.0)
        for argv in (["--base-url", "http://customer.example.com"],
                     ["--second-site", FIRST],
                     ["--second-site", "customer.example.com"],
                     ["--limit-ms", "0"]):
            with self.subTest(argv=argv):
                code, report = call_main(stack, *argv)
                self.assertEqual(code, 2)
                self.assertIsNone(report)
        self.assertEqual(stack.calls, [])

    def test_real_http_request_sends_the_site_and_authorization(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                headers = self.headers
                seen.append((headers["X-Frappe-Site-Name"], headers.get("Authorization"), self.path))
                body = b'{"message": 0}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = tenant_load_isolation.http_request("127.0.0.1", server.server_port)
            status, duration = request(SECOND, "/api/method/ping", {"Authorization": "token fake:fake"})
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual(status, 200)
        self.assertGreater(duration, 0)
        self.assertEqual(seen, [(SECOND, "token fake:fake", "/api/method/ping")])


if __name__ == "__main__":
    unittest.main()
