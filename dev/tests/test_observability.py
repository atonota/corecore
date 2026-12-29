"""G-149: Server-Timing header, first-party RUM collection point and the load trial script.

Expected values come from the G-149 text in src/data/requirements.json of the decision site:
first-party RUM with web-vitals, route templates and sampling, no third party, and
`Server-Timing` headers. These tests run without Frappe, so a fake `frappe` module stands in.
"""

import ast
import importlib
import json
import re
import subprocess
import sys
import types
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
PACKAGE = APP / "platform_core"
HOOKS = PACKAGE / "hooks.py"
API = PACKAGE / "api" / "observability.py"
CONTRACT = ROOT / "contracts" / "platform_core-observability.openapi.yaml"
LOAD_TRIAL = ROOT / "dev" / "load" / "load_trial.py"
HANDOFF = ROOT / "docs" / "handoff" / "g149-measurement.md"
BASELINE = ROOT / "docs" / "handoff" / "g149-baseline.md"
SERVER_TIMING = re.compile(r"app;dur=\d+(\.\d)?")
# Fields that would name or track a person. None of them may reach the RUM record.
PERSONAL_FIELDS = ("user", "email", "ip", "user_agent", "url", "session", "name", "full_name")


def fake_frappe():
    module = types.ModuleType("frappe")
    module.local = types.SimpleNamespace(session=types.SimpleNamespace(user="reader@example.test"))
    module.ValidationError = type("ValidationError", (Exception,), {})
    module.throw = lambda message, exc=Exception: (_ for _ in ()).throw(exc(message))
    module._ = lambda text: text
    return module


class FakeHeaders:
    def __init__(self):
        self.items = []

    def add(self, name, header_value):
        self.items.append((name, header_value))

    def getlist(self, name):
        return [header_value for key, header_value in self.items if key.lower() == name.lower()]


class FakeResponse:
    def __init__(self):
        self.headers = FakeHeaders()


class ObservabilityTestCase(unittest.TestCase):
    def setUp(self):
        self.frappe = fake_frappe()
        self.saved = {name: sys.modules.get(name) for name in ("frappe", "frappe.utils")}
        sys.modules["frappe"] = self.frappe
        # rum reads the market rules, and these import now_datetime from frappe.utils (CC-P329).
        sys.modules["frappe.utils"] = types.SimpleNamespace(now_datetime=lambda: None)
        sys.path.insert(0, str(APP))
        for name in list(sys.modules):
            if name.startswith("platform_core"):
                del sys.modules[name]

    def tearDown(self):
        sys.path.remove(str(APP))
        for name, module in self.saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        for name in list(sys.modules):
            if name.startswith("platform_core"):
                del sys.modules[name]


class TestServerTiming(ObservabilityTestCase):
    def load(self):
        return importlib.import_module("platform_core.observability.server_timing")

    def test_response_carries_server_timing(self):
        timing = self.load()
        clock = iter((10.0, 10.0125))
        timing.start_request_timer(clock=lambda: next(clock))
        response = FakeResponse()
        timing.add_server_timing(response, clock=lambda: next(clock))
        values = response.headers.getlist("Server-Timing")
        self.assertEqual(values, ["app;dur=12.5"])
        self.assertRegex(values[0], SERVER_TIMING)

    def test_guest_responses_do_not_carry_server_timing(self):
        timing = self.load()
        for user in ("Guest", "", None):
            with self.subTest(user=user):
                self.frappe.local.session.user = user
                timing.start_request_timer()
                response = FakeResponse()
                timing.add_server_timing(response)
                self.assertEqual(response.headers.getlist("Server-Timing"), [])

    def test_sign_in_response_has_no_timing_even_if_it_creates_a_session(self):
        timing = self.load()
        for path in (
            "/api/method/login",
            "/api/v2/method/login",
            "/api/method/platform_core.api.auth.keycloak_callback",
            # White label B4 (AJA-5417): the browser returns to the neutral public name.
            "/api/method/sign_in.complete",
        ):
            with self.subTest(path=path):
                timing.start_request_timer()
                response = FakeResponse()
                timing.add_server_timing(response, request=types.SimpleNamespace(path=path))
                self.assertEqual(response.headers.getlist("Server-Timing"), [])

    def test_form_login_response_does_not_carry_server_timing(self):
        timing = self.load()
        self.frappe.local.form_dict = {"cmd": "login"}
        timing.start_request_timer()
        response = FakeResponse()
        timing.add_server_timing(response, request=types.SimpleNamespace(path="/"))
        self.assertEqual(response.headers.getlist("Server-Timing"), [])

    def test_no_header_without_a_start_time(self):
        timing = self.load()
        response = FakeResponse()
        timing.add_server_timing(response)
        self.assertEqual(response.headers.getlist("Server-Timing"), [])

    def test_no_response_is_ignored(self):
        timing = self.load()
        timing.start_request_timer()
        timing.add_server_timing(None)

    def test_header_has_no_description_text(self):
        # A description could carry a route, a query or a name. Only the metric name and duration go out.
        self.assertEqual(self.load().format_server_timing({"app": 3.14159}), "app;dur=3.1")

    def test_long_duration_keeps_plain_milliseconds(self):
        # A slow report can take minutes. The value stays a plain number with one decimal, never 1.2e+06.
        header = self.load().format_server_timing({"app": 1234567.84})
        self.assertEqual(header, "app;dur=1234567.8")
        self.assertRegex(header, SERVER_TIMING)

    def test_hooks_register_the_timer(self):
        tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
        lists = {
            node.targets[0].id: [
                element.value for element in node.value.elts if isinstance(element, ast.Constant)
            ]
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.List)
        }
        start = "platform_core.observability.server_timing.start_request_timer"
        # The G-40 guard stays first (test_development_access_guard). The clock starts next.
        self.assertEqual(lists["before_request"][1], start)
        self.assertIn("platform_core.observability.server_timing.add_server_timing", lists["after_request"])


class TestRealUserMonitoring(ObservabilityTestCase):
    def load(self):
        return importlib.import_module("platform_core.observability.rum")

    def valid(self, **changes):
        beacon = {
            "route": "/panel/leave-application/:name",
            "metrics": {"LCP": 1840.5, "INP": 96, "CLS": 0.03, "FCP": 900, "TTFB": 210},
            "sample_rate": 0.1,
            "navigation_type": "navigate",
        }
        beacon.update(changes)
        return beacon

    def test_clean_beacon_keeps_only_allowed_fields(self):
        record = self.load().clean_beacon(self.valid())
        self.assertEqual(set(record), {"route", "metrics", "sample_rate", "navigation_type"})
        self.assertEqual(record["metrics"]["LCP"], 1840.5)

    def test_personal_fields_are_refused(self):
        rum = self.load()
        for field in PERSONAL_FIELDS:
            with self.subTest(field=field):
                with self.assertRaises(self.frappe.ValidationError):
                    rum.clean_beacon(self.valid(**{field: "ayse@example.test"}))

    def test_route_must_be_a_template(self):
        rum = self.load()
        for route in (
            "/panel/leave-application/HR-LAP-2026-00001",
            "/panel/user/ayse@example.test",
            "/panel/leave-application?employee=EMP-1",
            "/panel/leave-application#comment",
            "https://tenant.example.test/panel",
            "/panel/12",
            "panel",
            "/" + "a" * 300,
        ):
            with self.subTest(route=route):
                with self.assertRaises(self.frappe.ValidationError):
                    rum.clean_beacon(self.valid(route=route))

    def test_metric_names_and_ranges(self):
        rum = self.load()
        for metrics in (
            {},
            {"LCP": -1},
            {"LCP": float("nan")},
            {"LCP": 10**9},
            {"CLS": 500},
            {"LCP": "1000"},
            {"LCP": True},
            {"heap": 10},
        ):
            with self.subTest(metrics=metrics):
                with self.assertRaises(self.frappe.ValidationError):
                    rum.clean_beacon(self.valid(metrics=metrics))

    def test_sample_rate_and_navigation_type(self):
        rum = self.load()
        for changes in ({"sample_rate": 0}, {"sample_rate": 1.5}, {"navigation_type": "typed"}):
            with self.subTest(changes=changes):
                with self.assertRaises(self.frappe.ValidationError):
                    rum.clean_beacon(self.valid(**changes))
        for invalid_type in ([], {}, 42, None, True):
            with self.subTest(navigation_type=invalid_type):
                with self.assertRaises(self.frappe.ValidationError):
                    rum.clean_beacon(self.valid(navigation_type=invalid_type))
        record = rum.clean_beacon({"route": "/panel", "metrics": {"TTFB": 12}})
        self.assertEqual(record, {"route": "/panel", "metrics": {"TTFB": 12}, "sample_rate": 1.0})

    def test_store_writes_even_when_frappe_logs_only_errors(self):
        # Frappe sets its loggers to ERROR outside the dev server. The beacon line must still be written.
        import logging

        logger = logging.getLogger("test_observability.rum")
        logger.setLevel(logging.ERROR)
        logger.propagate = False
        self.frappe.logger = lambda *args, **kwargs: logger
        rum = self.load()
        record = rum.clean_beacon(self.valid())
        # assertLogs would lower the logger level itself, so a plain handler collects the lines.
        captured = []
        collector = logging.Handler(level=logging.DEBUG)
        collector.emit = captured.append
        logger.addHandler(collector)
        self.addCleanup(logger.removeHandler, collector)
        rum.store(record)
        self.assertEqual(len(captured), 1)
        line = captured[0].getMessage()
        self.assertEqual(json.loads(line), record)
        for field in PERSONAL_FIELDS:
            self.assertNotIn(f'"{field}"', line)

    def test_endpoint_reads_no_person(self):
        # The collection point stores the cleaned beacon only. It never reads who sent it.
        source = API.read_text(encoding="utf-8")
        for marker in ("session", "remote_addr", "get_request_header", "user_agent", "frappe.local.request"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, source)
        tree = ast.parse(source)
        collect = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "collect_rum")
        decorators = {ast.unparse(d) for d in collect.decorator_list}
        self.assertTrue(any(d.startswith("frappe.whitelist(") and "POST" in d for d in decorators))
        self.assertTrue(any(d.startswith("rate_limit(") for d in decorators))

    def test_contract_lists_the_endpoint_and_metrics(self):
        text = CONTRACT.read_text(encoding="utf-8")
        self.assertIn("/platform_core.api.observability.collect_rum:", text)
        for name in self.load().METRICS:
            with self.subTest(metric=name):
                self.assertIn(name, text)
        self.assertIn("platform_core.api.observability.collect_rum", HOOKS.read_text(encoding="utf-8"))


class BrokenStatusHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.wfile.write(b"not an http status line\r\n\r\n")

    def log_message(self, *_args):
        return


class TestLoadTrial(unittest.TestCase):
    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(LOAD_TRIAL), *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def load(self):
        sys.path.insert(0, str(LOAD_TRIAL.parent))
        try:
            return importlib.import_module("load_trial")
        finally:
            sys.path.remove(str(LOAD_TRIAL.parent))

    def test_refuses_a_remote_target(self):
        for url in ("https://tenant.example.test", "http://10.0.0.5:8000", "http://localhost.evil.test"):
            with self.subTest(url=url):
                script_run = self.run_script("--base-url", url, "--requests", "1")
                self.assertEqual(script_run.returncode, 2, script_run.stderr)
                self.assertIn("local", script_run.stderr)

    def test_percentiles_and_server_timing_parse(self):
        trial = self.load()
        self.assertEqual(trial.percentile([1, 2, 3, 4], 50), 2)
        self.assertEqual(trial.percentile([1, 2, 3, 4], 95), 4)
        self.assertEqual(trial.server_duration("db;dur=2, app;dur=12.5"), 12.5)
        self.assertIsNone(trial.server_duration(None))

    def test_broken_response_counts_as_an_error(self):
        # A response without a valid status line must not stop the whole trial.
        trial = self.load()
        server = trial.ThreadingHTTPServer(("127.0.0.1", 0), BrokenStatusHandler)
        thread = trial.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        status, _elapsed, server_ms = trial.one_request("127.0.0.1", server.server_port, "/", None)
        self.assertIsNone(status)
        self.assertIsNone(server_ms)

    def test_short_trial_against_a_local_server(self):
        script_run = self.run_script("--self-test")
        self.assertEqual(script_run.returncode, 0, script_run.stderr)
        self.assertIn('"p95_ms"', script_run.stdout)
        self.assertIn('"server_timing_missing": 0', script_run.stdout)


class TestMeasurementDocs(unittest.TestCase):
    """The handoff note and the baseline report must match the code."""

    def test_handoff_names_the_responses_without_the_header(self):
        text = HANDOFF.read_text(encoding="utf-8")
        self.assertNotIn("Her sunucu yanıtı `Server-Timing` başlığını taşır", text)
        self.assertIn("Misafir yanıtı", text)
        self.assertIn("AJA-5942", text)

    def test_handoff_points_to_job_and_queue_wait_times(self):
        text = HANDOFF.read_text(encoding="utf-8")
        self.assertNotIn("RQ kuyruk bekleme süresi bu işte yoktur", text)
        for marker in ("monitor.json.log", "job.wait", "long_query_time"):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

    def test_baseline_report_has_the_trial_table_and_open_steps(self):
        text = BASELINE.read_text(encoding="utf-8")
        for marker in (
            "| Yol | İstek | Hata | İstemci p95 | Sunucu p95 |",
            "`/api/method/ping`",
            "`/login`",
            "not_run",
            "ölçülmüş kapasite",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
