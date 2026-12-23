import re
import secrets
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from datetime import date
from unittest.mock import patch

import scans


class SecurityScanTests(unittest.TestCase):
    def test_external_targets_are_rejected(self):
        for target in ("http://example.com", "http://localhost",
                       "http://127.0.0.1@example.com", "http://bad..localhost",
                       "http://user@127.0.0.1", "http://:@127.0.0.1",
                       "http://dev.localhost.", "https://127.0.0.1",
                       "http://[::1]", "http://127.1",
                       "http://127.0.0.1:0", "http://127.0.0.1:65536"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                scans.local_target(target)

    def test_local_virtual_host_is_preserved(self):
        self.assertEqual(scans.local_target("http://dev.localhost:8080"), ("dev.localhost", 8080))

    def test_uppercase_local_target(self):
        self.assertEqual(scans.local_target("http://DEV.LOCALHOST"), ("dev.localhost", 80))

    def test_ci_fails_when_required_check_did_not_run(self):
        result = scans.Result("ZAP Baseline", "—", "—", "not_run")
        self.assertEqual(scans.exit_status([result], ci=True), 1)
        self.assertEqual(scans.exit_status([result], ci=False), 0)

    def test_old_and_in_progress_records_do_not_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with patch.object(scans, "source_state", return_value={"commit": "one", "dirty": False}):
                scans.save(path, "full", [scans.Result("Bandit", "1", "bandit", "pass")])
            with patch.object(scans, "source_state", return_value={"commit": "two", "dirty": False}):
                self.assertNotIn("`pass`", scans.report(path))
                scans.save(path, "full", [])
                self.assertIn("`not_run`", scans.report(path))

    def test_bandit_exception_requires_owner_and_unexpired_date(self):
        item = {"rule": "B603", "file": "example.py", "line": 2,
                "owner": "dev", "reason": "Fixed argv.", "ignoreUntil": "2026-12-01"}
        self.assertTrue(scans.valid_exception(item, date(2026, 11, 22)))
        self.assertFalse(scans.valid_exception({**item, "owner": ""}, date(2026, 11, 22)))
        self.assertFalse(scans.valid_exception(item, date(2026, 12, 2)))

    def test_dependency_locks_include_root_and_exclude_fixtures(self):
        files = ["package-lock.json", "apps/a/requirements.txt",
                 "dev/security/fixtures/requirements.txt"]
        self.assertEqual(scans.dependency_locks(files), files[:2])

    def test_dependency_locks_include_the_press_image_lock(self):
        # Review 1, finding 3: the Press image lock has its own file name.
        files = ["deploy/images/press-requirements.lock.txt", "deploy/images/press-requirements.in"]
        self.assertEqual(scans.dependency_locks(files), files[:1])
        self.assertEqual(scans.osv_lockfile(files[0]), f"requirements.txt:{files[0]}")
        self.assertEqual(scans.osv_lockfile("package-lock.json"), "package-lock.json")

    def test_security_gate_scans_the_press_lock(self):
        gate = (scans.ROOT / "dev/bin/security-audit").read_text()
        self.assertIn("dev/security/scans.py press-lock", gate)
        self.assertEqual(str(scans.PRESS_LOCK), "deploy/images/press-requirements.lock.txt")
        self.assertTrue((scans.ROOT / scans.PRESS_LOCK).is_file())

    def press_lock_scan(self, report_code, report, scanner="/opt/osv-scanner"):
        fixture = {"results": [{"packages": [{"vulnerabilities": [{"id": "GHSA-hmr4-m2h5-33qx"}]}]}]}
        calls = []

        def run_json(command):
            calls.append(command)
            return (1, fixture) if str(scans.FIXTURES / "requirements.txt") in command else (report_code, report)

        with patch.object(scans, "osv_scanner", return_value=scanner), \
                patch.object(scans.subprocess, "check_output", return_value=f"osv-scanner version: {scans.OSV}\n"), \
                patch.object(scans, "validate_osv_inputs"), \
                patch.object(scans, "run_json", side_effect=run_json):
            result = scans.scan_press_lock()
        return result, calls

    def test_press_lock_scan_fails_on_a_finding(self):
        report = {"results": [{"source": {"path": str(scans.ROOT / scans.PRESS_LOCK)}, "packages": [
            {"package": {"name": "paramiko", "version": "3.3.1"}, "vulnerabilities": [{"id": "PYSEC-2026-1758"}]}]}]}
        result, calls = self.press_lock_scan(1, report)
        self.assertEqual(result.status, "fail")
        self.assertIn(f"{scans.PRESS_LOCK} · paramiko 3.3.1 · PYSEC-2026-1758", result.findings)
        scan = calls[-1]
        self.assertEqual(scan[0], "/opt/osv-scanner")
        self.assertIn("--offline", scan)
        self.assertEqual(scan[scan.index("--config") + 1], str(scans.PRESS_OSV_CONFIG))
        self.assertEqual(scan[scan.index("--lockfile") + 1], f"requirements.txt:{scans.PRESS_LOCK}")

    def test_press_lock_scan_passes_without_findings(self):
        result, _ = self.press_lock_scan(0, {"results": []})
        self.assertEqual(result.status, "pass")

    def test_press_lock_scan_fails_without_the_scanner(self):
        # The gate must not pass a scan that did not run.
        with patch.object(scans, "osv_scanner", return_value=None):
            self.assertEqual(scans.scan_press_lock().status, "fail")

    def scanner_files(self, path_bytes, local_bytes):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        on_path = directory / "path-osv-scanner"
        on_path.write_bytes(path_bytes)
        on_path.chmod(0o755)
        home = directory / "home"
        (home / "bin").mkdir(parents=True)
        if local_bytes is not None:
            (home / "bin" / "osv-scanner").write_bytes(local_bytes)
            (home / "bin" / "osv-scanner").chmod(0o755)
        return str(on_path), home

    def test_scanner_on_path_must_match_the_pinned_checksum(self):
        # Review 2, small finding 1: a scanner on PATH was checked only by its version line.
        import hashlib

        pinned = b"pinned scanner"
        cases = (
            (pinned, None, "path"),
            (b"other scanner", pinned, "local"),
            (b"other scanner", None, None),
            (b"other scanner", b"changed local copy", None),
        )
        for path_bytes, local_bytes, expected in cases:
            with self.subTest(path=path_bytes, local=local_bytes):
                on_path, home = self.scanner_files(path_bytes, local_bytes)
                with patch.object(scans.shutil, "which", return_value=on_path), \
                        patch.object(scans, "OSV_HOME", home), \
                        patch.object(scans, "osv_pinned_sum", return_value=hashlib.sha256(pinned).hexdigest()):
                    found = scans.osv_scanner()
                want = {"path": on_path, "local": str(home / "bin" / "osv-scanner"), None: None}[expected]
                self.assertEqual(found, want)

    def test_scanner_is_refused_on_a_platform_without_a_pin(self):
        on_path, home = self.scanner_files(b"scanner", b"scanner")
        with patch.object(scans.shutil, "which", return_value=on_path), \
                patch.object(scans, "OSV_HOME", home), \
                patch.object(scans, "osv_pinned_sum", return_value=None):
            self.assertIsNone(scans.osv_scanner())

    def test_pinned_checksums_come_from_tool_versions(self):
        for machine in ("Darwin-arm64", "Linux-x86_64", "Linux-aarch64"):
            system, arch = machine.split("-")
            with self.subTest(machine=machine), \
                    patch.object(scans.platform, "system", return_value=system), \
                    patch.object(scans.platform, "machine", return_value=arch):
                self.assertRegex(scans.osv_pinned_sum() or "", r"^[0-9a-f]{64}$")
        with patch.object(scans.platform, "system", return_value="Windows"):
            self.assertIsNone(scans.osv_pinned_sum())

    def test_wcmatch_exception_applies_only_to_the_press_lock(self):
        # Review 2, small finding 2: one config for every lock would also hide wcmatch elsewhere.
        import tomllib

        general = tomllib.loads((scans.ROOT / scans.OSV_CONFIG).read_text())
        press = tomllib.loads((scans.ROOT / scans.PRESS_OSV_CONFIG).read_text())
        self.assertEqual(general.get("IgnoredVulns", []), [])
        self.assertIn("GHSA-53pm-wgxf-c6qf", {item["id"] for item in press["IgnoredVulns"]})
        locks = scans.dependency_locks(scans.git("ls-files", "-z").split("\0"))
        with_wcmatch = {lock for lock in locks
                        if re.search(r"(?mi)^\W*wcmatch\b", (scans.ROOT / lock).read_text())}
        self.assertEqual(with_wcmatch, {str(scans.PRESS_LOCK)})

    def test_filelock_exceptions_follow_the_locked_version(self):
        # AJA-7174: the base image pins filelock below the fixed 4.3.0. Each exception names the
        # locked version and has a decision record, so a lock that moves filelock fails here.
        import json
        import tomllib

        press = tomllib.loads((scans.ROOT / scans.PRESS_OSV_CONFIG).read_text())
        locked = re.search(r"(?m)^filelock==(\S+)", (scans.ROOT / scans.PRESS_LOCK).read_text())[1]
        ignored = [entry for entry in press["IgnoredVulns"] if "filelock" in entry["reason"]]
        self.assertEqual(len(ignored), 30)
        records = scans.ROOT / "dev/security/advisories/records"
        for entry in ignored:
            with self.subTest(entry["id"]):
                self.assertIn(f"filelock {locked} ", entry["reason"])
                record = json.loads((records / f"{entry['id']}.json").read_text())
                self.assertIn(record["decision"], ("schedule", "not_applicable"))
                self.assertEqual(record["deployed_version"], f"filelock {locked}")

    def test_pillow_exception_follows_the_locked_version(self):
        # GHSA-rr9w-vmjp-9cg9 (2026-12-22): every Pillow release up to 13.0.0 is affected and no
        # fixed release exists. The exception names the locked version and has a decision record,
        # so a lock that moves Pillow fails here and the exception is reviewed again.
        import json
        import tomllib

        press = tomllib.loads((scans.ROOT / scans.PRESS_OSV_CONFIG).read_text())
        locked = re.search(r"(?m)^pillow==(\S+)", (scans.ROOT / scans.PRESS_LOCK).read_text())[1]
        ignored = [entry for entry in press["IgnoredVulns"] if entry["id"] == "GHSA-rr9w-vmjp-9cg9"]
        self.assertEqual(len(ignored), 1)
        self.assertIn(f"Pillow {locked} ", ignored[0]["reason"])
        record = json.loads((scans.ROOT / "dev/security/advisories/records/GHSA-rr9w-vmjp-9cg9.json").read_text())
        self.assertEqual(record["decision"], "schedule")
        self.assertEqual(record["deployed_version"], f"Pillow {locked}")

    def test_wcmatch_globstar_exception_follows_the_locked_version(self):
        # GHSA-5fhc-4v76-7q52 (2026-12-22): wcmatch up to 12.0.4 is affected and the fix is 13.0.0.
        # semgrep 1.79.0 pins wcmatch~=8.3, so the Press lock cannot move yet. The exception names
        # the locked version and has a decision record, so a lock that moves wcmatch fails here.
        import json
        import tomllib

        press = tomllib.loads((scans.ROOT / scans.PRESS_OSV_CONFIG).read_text())
        locked = re.search(r"(?m)^wcmatch==(\S+)", (scans.ROOT / scans.PRESS_LOCK).read_text())[1]
        ignored = [entry for entry in press["IgnoredVulns"] if entry["id"] == "GHSA-5fhc-4v76-7q52"]
        self.assertEqual(len(ignored), 1)
        self.assertIn(f"wcmatch {locked} ", ignored[0]["reason"])
        self.assertEqual(ignored[0]["ignoreUntil"], ignored[0]["effectiveUntil"])
        record = json.loads((scans.ROOT / "dev/security/advisories/records/GHSA-5fhc-4v76-7q52.json").read_text())
        self.assertEqual(record["decision"], "schedule")
        self.assertTrue(record["deployed_version"].startswith(f"wcmatch {locked} "))

    def test_full_scan_uses_the_press_exceptions_only_for_the_press_lock(self):
        calls = []

        def run_json(command):
            calls.append(command)
            return 0, {"results": []}

        locks = ["dev/security/requirements.txt", str(scans.PRESS_LOCK)]
        with patch.object(scans, "osv_scanner", return_value="/opt/osv-scanner"), \
                patch.object(scans, "dependency_locks", return_value=list(locks)), \
                patch.object(scans, "git", return_value=""), \
                patch.object(scans, "verify_python_lock"), \
                patch.object(scans.subprocess, "check_output", return_value=f"osv-scanner version: {scans.OSV}\n"), \
                patch.object(scans, "validate_osv_inputs"), \
                patch.object(scans, "osv_fixture_check"), \
                patch.object(scans, "run_json", side_effect=run_json):
            result = scans.scan_dependencies()
        self.assertEqual(result.status, "pass")
        by_config = {}
        for command in calls:
            lockfiles = [command[i + 1] for i, arg in enumerate(command) if arg == "--lockfile"]
            by_config.setdefault(command[command.index("--config") + 1], []).extend(lockfiles)
        self.assertEqual(by_config, {
            str(scans.OSV_CONFIG): ["dev/security/requirements.txt"],
            str(scans.PRESS_OSV_CONFIG): [f"requirements.txt:{scans.PRESS_LOCK}"],
        })

    def test_osv_exception_names_its_owner_in_the_reason(self):
        # OSV-Scanner 2.7.1 refuses unknown keys such as "owner", so the owner opens the reason.
        item = {"id": "GHSA-53pm-wgxf-c6qf", "reason": "Owner: press-tr. Not reachable.",
                "ignoreUntil": "2027-02-23", "effectiveUntil": "2027-02-23"}
        today = date(2026, 11, 23)
        self.assertTrue(scans.osv_exception_valid(item, today))
        self.assertFalse(scans.osv_exception_valid({**item, "reason": "Not reachable."}, today))
        self.assertFalse(scans.osv_exception_valid({**item, "reason": "Owner: press-tr."}, today))
        self.assertFalse(scans.osv_exception_valid({**item, "owner": "press-tr"}, today))
        self.assertFalse(scans.osv_exception_valid({**item, "effectiveUntil": "2027-03-01"}, today))
        self.assertFalse(scans.osv_exception_valid(item, date(2027, 2, 24)))

    def test_repository_osv_exceptions_are_valid_and_readable_by_the_scanner(self):
        import tomllib

        configs = (scans.OSV_CONFIG, scans.PRESS_OSV_CONFIG)
        for path in configs:
            config = tomllib.loads((scans.ROOT / path).read_text())
            for item in config.get("IgnoredVulns", []):
                with self.subTest(config=path.name, id=item.get("id")):
                    self.assertTrue(scans.osv_exception_valid(item, date.today()))
        scanner = scans.osv_scanner()
        if scanner is None:
            self.skipTest("OSV-Scanner is not installed (dev/security/osv-setup)")
        for path in configs:
            with self.subTest(scanner_config=path.name):
                process = scans.subprocess.run(
                    [scanner, "scan", "source", "--offline", "--no-resolve", "--format", "json", "--config",
                     str(path), "--lockfile", str(scans.FIXTURES / "requirements.txt")],
                    cwd=scans.ROOT, capture_output=True, text=True,
                    env={**scans.os.environ, "OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY": str(scans.OSV_HOME / "db")})
                self.assertNotIn("config file", process.stderr)

    def test_local_check_does_not_follow_redirects(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers["Host"]))
                self.send_response(302)
                self.send_header("Location", "https://example.com/")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()

            def log_message(self, *_args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            port = server.server_port
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with tempfile.TemporaryDirectory() as directory:
                    with patch.object(scans, "RESULTS", Path(directory)), \
                            patch.object(scans, "scan_zap", return_value=scans.Result("ZAP passive scan", "1", "zap", "pass")), \
                            patch.object(scans, "source_state", return_value={"commit": "a", "dirty": False}):
                        self.assertEqual(scans.scan_local(f"http://dev.localhost:{port}"), 0)
                        self.assertIn("`pass`", scans.report(Path(directory)))
            finally:
                server.shutdown()
                thread.join()

        self.assertEqual(requests, [("/", f"dev.localhost:{port}")])

    def test_unavailable_site_is_not_run_and_fails_ci(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(scans, "RESULTS", Path(directory)):
                with patch.object(scans.http.client.HTTPConnection, "request", side_effect=ConnectionRefusedError):
                    self.assertEqual(scans.scan_local("http://127.0.0.1:8000", ci=True), 1)
                results = scans.read_record(Path(directory), "local")["results"]
                self.assertEqual([result["status"] for result in results], ["not_run", "not_run"])

    def test_scorecard_distinguishes_zero_from_missing_measurement(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with patch.object(scans, "source_state", return_value={"commit": "a", "dirty": False}):
                scans.save(path, "full", [scans.Result("Bandit", "1.9.4", "bandit", "fail")])
                scorecard = scans.scorecard(path, open_findings=0, package_vulnerabilities=15)
            self.assertIn("| Open findings | 0 |", scorecard)
            self.assertIn("| Dependency vulnerabilities | 15 |", scorecard)
            self.assertIn("| Rejected requests | Not measured |", scorecard)
            self.assertIn("| Failed checks | 1 |", scorecard)

    def test_report_keeps_skipped_results_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with patch.object(scans, "source_state", return_value={"commit": "a", "dirty": False}):
                scans.save(path, "full", [scans.Result("Bandit", "1.9.4", "bandit -r backend", "fail")])
                report = scans.report(path)
            self.assertIn("| Bandit | 1.9.4 | `bandit -r backend` | `fail` |", report)
            self.assertIn("`not_run`", report)


class FixtureApi(BaseHTTPRequestHandler):
    """Serve the fixture contract with a configurable answer."""

    answer = 500
    calls = []

    def do_GET(self):
        type(self).calls.append(("GET", self.path, self.headers.get("Host"), self.headers.get("Cookie")))
        body = b'{"message": "ok"}' if type(self).answer == 200 else b'{"error": "boom"}'
        self.send_response(type(self).answer if self.path.startswith("/api/method/fixture.read") else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        type(self).calls.append(("POST", self.path, self.headers.get("Host"), self.headers.get("Cookie")))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args):
        pass


def serve(answer):
    handler = type("Api", (FixtureApi,), {"answer": answer, "calls": []})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    return server, thread, handler


def stop(server, thread):
    server.shutdown()
    thread.join()
    server.server_close()


class CleanEnvironment(unittest.TestCase):
    """Keep a developer's test user out of these runs."""

    def setUp(self):
        environment = patch.dict(scans.os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("FS_API_TEST_USER", "FS_API_TEST_PASSWORD"):
            scans.os.environ.pop(name, None)


class ContractScanTests(CleanEnvironment):
    fixture = [str(scans.CONTRACT_FIXTURE)]

    def test_external_contract_targets_are_rejected(self):
        for target in ("http://example.com", "http://10.0.0.1:8000", "http://localhost:8000"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                scans.scan_contracts(target)

    def test_missing_target_is_not_run(self):
        self.assertEqual(scans.scan_contracts(None).status, "not_run")

    def test_closed_site_is_not_run(self):
        with HTTPServer(("127.0.0.1", 0), FixtureApi) as server:
            port = server.server_port
        result = scans.scan_contracts(f"http://dev.localhost:{port}")
        self.assertEqual(result.status, "not_run")
        self.assertEqual(scans.exit_status([result], ci=True), 1)

    def test_command_reads_only_by_default(self):
        command = scans.contract_command("c.yaml", 8001, "config.toml", "report.json")
        self.assertEqual(command[command.index("--include-method") + 1], "GET")
        self.assertIn("--max-redirects", command)
        self.assertIn("schemathesis@" + scans.VERSIONS["SCHEMATHESIS_VERSION"], command)
        self.assertEqual(command[command.index("--origin") + 1], "http://127.0.0.1:8001")
        writes = scans.contract_command("c.yaml", 8001, "config.toml", "report.json", writes=True)
        self.assertNotIn("--include-method", writes)

    def test_version_is_exact(self):
        self.assertRegex(scans.VERSIONS["SCHEMATHESIS_VERSION"], r"^\d+\.\d+\.\d+$")

    def test_administrator_is_refused(self):
        server, thread, _handler = serve(200)
        try:
            with patch.dict(scans.os.environ, {"FS_API_TEST_USER": "Administrator",
                                               "FS_API_TEST_PASSWORD": secrets.token_hex(8)}):
                result = scans.scan_contracts(f"http://127.0.0.1:{server.server_port}",
                                              contracts=self.fixture)
        finally:
            stop(server, thread)
        self.assertEqual(result.status, "fail")

    @unittest.skipUnless(shutil.which("uvx"), "uvx is required for the Schemathesis run.")
    def test_contracts_without_read_operations_are_not_run(self):
        server, thread, _handler = serve(200)
        try:
            with tempfile.TemporaryDirectory() as directory:
                contract = Path(directory) / "writes.yaml"
                contract.write_text('openapi: 3.1.0\ninfo: {title: W, version: "1"}\npaths:\n'
                                    '  /api/method/fixture.write:\n    post:\n'
                                    '      responses: {"200": {description: OK}}\n')
                with patch.object(scans, "contract_fixture_found", return_value=True):
                    result = scans.scan_contracts(f"http://127.0.0.1:{server.server_port}",
                                                  contracts=[str(contract)])
        finally:
            stop(server, thread)
        self.assertEqual(result.status, "not_run")
        self.assertEqual(scans.exit_status([result], ci=True), 1)

    def test_findings_name_contract_check_and_operation(self):
        report = {"complete": True, "errors": [], "failures": [
            {"code": "ST101", "title": "Server error", "operations": ["GET /a", "GET /b"]}]}
        self.assertEqual(scans.contract_findings(report, "contracts/x.yaml"), (
            "contracts/x.yaml · ST101 Server error · GET /a",
            "contracts/x.yaml · ST101 Server error · GET /b"))
        with self.assertRaises(ValueError):
            scans.contract_findings({"complete": False, "errors": [], "failures": []}, "x.yaml")


@unittest.skipUnless(shutil.which("uvx"), "uvx is required for the Schemathesis run.")
class SchemathesisRunTests(CleanEnvironment):
    fixture = [str(scans.CONTRACT_FIXTURE)]

    def run_against(self, answer, **options):
        server, thread, handler = serve(answer)
        try:
            result = scans.scan_contracts(f"http://dev.localhost:{server.server_port}",
                                          contracts=self.fixture, **options)
        finally:
            stop(server, thread)
        return result, handler.calls

    def test_server_error_fails_and_writes_are_not_sent(self):
        result, calls = self.run_against(500)
        self.assertEqual(result.status, "fail")
        self.assertTrue(any("ST101" in finding and "GET /api/method/fixture.read" in finding
                            for finding in result.findings), result.findings)
        self.assertNotIn("POST", {method for method, *_rest in calls})
        self.assertTrue(all(host.startswith("dev.localhost:") for _method, _path, host, _cookie in calls))

    def test_conforming_site_passes(self):
        result, _calls = self.run_against(200)
        self.assertEqual(result.status, "pass", result.findings)

    def test_session_cookie_comes_from_environment(self):
        server, thread, handler = serve(200)
        try:
            findings = scans.run_contract(self.fixture[0], "dev.localhost", server.server_port,
                                          sid="fixture-sid")
        finally:
            stop(server, thread)
        self.assertEqual(findings[0], ())
        self.assertEqual({cookie for *_rest, cookie in handler.calls}, {"sid=fixture-sid"})

    def test_absolute_and_relative_servers_stay_on_loopback(self):
        for base in ("https://example.com/api/method", "/api/method"):
            server, thread, handler = serve(200)
            try:
                with tempfile.TemporaryDirectory() as directory:
                    contract = Path(directory) / "servers.yaml"
                    contract.write_text(f'openapi: 3.1.0\ninfo: {{title: S, version: "1"}}\n'
                                        f'servers: [{{url: "{base}"}}]\npaths:\n'
                                        '  /fixture.read:\n    get:\n'
                                        '      responses: {"200": {description: OK}}\n')
                    scans.run_contract(str(contract), "dev.localhost", server.server_port)
            finally:
                stop(server, thread)
            paths = {path.split("?")[0] for _method, path, _host, _cookie in handler.calls}
            with self.subTest(base=base):
                self.assertIn("/api/method/fixture.read", paths)

    def test_writes_require_explicit_option(self):
        _result, calls = self.run_against(200, writes=True)
        self.assertIn("POST", {method for method, *_rest in calls})


if __name__ == "__main__":
    unittest.main()
