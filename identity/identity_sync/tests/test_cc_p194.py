# SPDX-License-Identifier: MIT
"""CC-P194: expose identity-sync dead-letter backlog and reconciliation metrics on GET /metrics.

Acceptance criteria:
- CC-P194-A: three events fail delivery. GET /metrics returns the open event count as 3 in
  Prometheus text format, exposes counts by state (`failed`, `unknown`), the age of the oldest
  open event in seconds, and the Unix timestamp of the last successful reconciliation.
- CC-P194-B: an unauthenticated request to GET /metrics returns HTTP 401. Non-operator clients
  receive HTTP 403, and the endpoint is not exposed on the public edge proxy.

The test runs a local identity-sync HTTP server on 127.0.0.1 against FakeKeycloak, FakePress and
FakeTenant servers without external network access.
"""

from __future__ import annotations

import base64
import dataclasses
import http.client
import json
import pathlib
import re
import threading
import unittest
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from identity_sync.app import build_app
from identity_sync.auth import TokenRejected
from identity_sync.config import Settings
from identity_sync.mapping import Tenant
from identity_sync.server import make_server

from . import fakes
from .contract_tools import load_yaml, schema_errors
from .test_server import NOW, sign

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
CONTRACT = load_yaml((REPO_ROOT / "contracts" / "identity_sync.openapi.yaml").read_text(encoding="utf-8"))
ALERTS_PATH = REPO_ROOT / "deploy" / "monitoring" / "prometheus" / "alerts.rules.json"
EDGE_CADDY_TEMPLATES = (
    REPO_ROOT / "deploy" / "compose" / "site.caddy.template",
    REPO_ROOT / "deploy" / "compose" / "site.tenantless.caddy.template",
    REPO_ROOT / "deploy" / "host" / "edge-proxy.caddy.template",
)

TENANT_ALPHA = "company-a"
ORG_ALPHA_ID = "22222222-2222-4222-8222-222222222222"
FIRST_SUBJECT = "11111111-1111-4111-8111-111111111111"
SECOND_SUBJECT = "33333333-3333-4333-8333-333333333333"
THIRD_SUBJECT = "44444444-4444-4444-8444-444444444444"

METRIC_LINE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([a-zA-Z_][a-zA-Z0-9_]*=\"[^\"]*\")\})? ([0-9]+(?:\.[0-9]+)?)$"
)


@dataclasses.dataclass(frozen=True)
class ParsedPrometheusScrape:
    """Parsed Prometheus text exposition payload from GET /metrics."""

    help_by_metric: dict[str, str]
    type_by_metric: dict[str, str]
    samples: dict[tuple[str, str], float]

    def dead_letters_count(self, state_name: str) -> int:
        sample_value = self.samples[("identity_sync_dead_letters", f'state="{state_name}"')]
        return int(sample_value)

    def open_dead_letters_total(self) -> int:
        return sum(
            int(sample_value)
            for (metric_name, _label), sample_value in self.samples.items()
            if metric_name == "identity_sync_dead_letters"
        )

    def oldest_age_seconds(self) -> float:
        return self.samples[("identity_sync_dead_letter_oldest_age_seconds", "")]

    def last_reconcile_timestamp_seconds(self) -> float:
        return self.samples[("identity_sync_reconcile_last_success_timestamp_seconds", "")]


def parse_prometheus_text(document: str) -> ParsedPrometheusScrape:
    """Validate and parse a Prometheus 0.0.4 text exposition body."""
    if not document.endswith("\n"):
        raise AssertionError("Prometheus text output must end with a newline")
    help_by_metric: dict[str, str] = {}
    type_by_metric: dict[str, str] = {}
    samples: dict[tuple[str, str], float] = {}
    for raw_line in document.splitlines():
        if not raw_line:
            continue
        if raw_line.startswith("# HELP "):
            parts = raw_line[len("# HELP ") :].split(" ", 1)
            if len(parts) != 2 or not parts[1].strip():
                raise AssertionError(f"malformed HELP line: {raw_line!r}")
            help_by_metric[parts[0]] = parts[1]
            continue
        if raw_line.startswith("# TYPE "):
            parts = raw_line[len("# TYPE ") :].split(" ", 1)
            if len(parts) != 2:
                raise AssertionError(f"malformed TYPE line: {raw_line!r}")
            type_by_metric[parts[0]] = parts[1]
            continue
        if raw_line.startswith("#"):
            continue
        matched = METRIC_LINE.fullmatch(raw_line)
        if matched is None:
            raise AssertionError(f"malformed sample line: {raw_line!r}")
        metric_name = matched.group(1)
        label_clause = matched.group(2) or ""
        sample_key = (metric_name, label_clause)
        if sample_key in samples:
            raise AssertionError(f"duplicate sample {sample_key!r}")
        samples[sample_key] = float(matched.group(3))
    return ParsedPrometheusScrape(
        help_by_metric=help_by_metric,
        type_by_metric=type_by_metric,
        samples=samples,
    )


def _exchange_client_credentials(keycloak_url: str, client_id: str, client_credential: str) -> str:
    """Obtain an aud-identity-sync bearer credential from FakeKeycloak over 127.0.0.1."""
    parsed = urlsplit(keycloak_url)
    if parsed.hostname != "127.0.0.1" or parsed.port is None:
        raise AssertionError(f"expected loopback FakeKeycloak URL: {keycloak_url}")
    basic_pair = base64.b64encode(f"{client_id}:{client_credential}".encode("utf-8")).decode("ascii")
    encoded_form = urlencode({"grant_type": "client_credentials", "scope": "aud-identity-sync"}).encode("utf-8")
    connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=10.0)
    try:
        connection.request(
            "POST",
            f"/realms/{fakes.ISSUER_REALM}/protocol/openid-connect/token",
            body=encoded_form,
            headers={
                "Authorization": f"Basic {basic_pair}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        reply = connection.getresponse()
        payload = json.loads(reply.read().decode("utf-8"))
        if reply.status != 200 or not isinstance(payload, dict):
            raise RuntimeError("FakeKeycloak refused client credentials")
        return str(payload["access_token"])
    finally:
        connection.close()


class MetricsEndpointTest(unittest.TestCase):
    def setUp(self) -> None:
        self.keycloak = fakes.FakeKeycloak()
        self.press = fakes.FakePress()
        self.tenant_alpha = fakes.FakeTenant()
        for fake_server in (self.keycloak, self.press, self.tenant_alpha):
            self.addCleanup(fake_server.close)

        self.press.teams[ORG_ALPHA_ID] = {"name": TENANT_ALPHA, "members": set()}
        self.org_alpha = self.keycloak.add_organization(ORG_ALPHA_ID, TENANT_ALPHA)

        self.client_credentials = {
            "identity-sync": uuid4().hex,
            "identity-sync-operator": uuid4().hex,
            f"site-{TENANT_ALPHA}-service": uuid4().hex,
            "ai-agent": uuid4().hex,
            "press-service": uuid4().hex,
            "unlisted-client": uuid4().hex,
        }
        self.issued_bearers: dict[str, str] = {}
        self._install_keycloak_token_endpoint()

        tenants = (Tenant(name=TENANT_ALPHA, base_url=self.tenant_alpha.url, organization=TENANT_ALPHA),)
        site_clients = frozenset({f"site-{TENANT_ALPHA}-service"})
        self.settings = Settings(
            keycloak_public_url=self.keycloak.url,
            realm=fakes.ISSUER_REALM,
            client_id="identity-sync",
            client_secret=self.client_credentials["identity-sync"],
            press_url=self.press.url,
            tenants=tenants,
            webhook_secret=fakes.WEBHOOK_SECRET,
            db_path=":memory:",
            admin_scope=fakes.ADMIN_SCOPE,
            digest_key=fakes.DIGEST_KEY,
            http_timeout=5.0,
            realm_id=fakes.REALM_ID,
            execute_azp=site_clients,
            session_azp=site_clients,
            operator_azp=frozenset({"identity-sync-operator"}),
            preview_azp=frozenset({"ai-agent"}),
            deletion_azp=frozenset({"press-service"}),
            trial_azp=frozenset({"press-service"}),
        )
        self.now = float(NOW)
        self._event_seq = 0
        self.sleeps: list[float] = []
        self.app = build_app(self.settings, sleep=self.sleeps.append, clock=lambda: self.now)
        self.addCleanup(self.app.close)
        self.httpd = make_server(
            self.app,
            self._verify_bearer,
            host="127.0.0.1",
            port=0,
            request_timeout=2.0,
            clock=lambda: self.now,
        )
        server_thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        server_thread.start()
        self.addCleanup(server_thread.join, 5)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    def _install_keycloak_token_endpoint(self) -> None:
        def issue_token(recorded: fakes.Recorded) -> fakes.Reply:
            form_fields = recorded.form()
            scope = (form_fields.get("scope") or [""])[0]
            auth_header = recorded.headers.get("authorization", "")
            if auth_header.startswith("Basic "):
                decoded = base64.b64decode(auth_header.removeprefix("Basic ")).decode("utf-8")
                caller_id, _, given_credential = decoded.partition(":")
            else:
                caller_id = (form_fields.get("client_id") or [""])[0]
                given_credential = (form_fields.get("client_secret") or [""])[0]
            if not caller_id or self.client_credentials.get(caller_id) != given_credential:
                return 401, {"error": "invalid_client"}
            if scope == fakes.ADMIN_SCOPE or scope.startswith("aud-press") or scope.startswith("aud-site-"):
                return 200, {"access_token": f"token-for:{scope}", "expires_in": 300}
            if scope == "aud-identity-sync":
                bearer = uuid4().hex
                self.issued_bearers[bearer] = caller_id
                return 200, {"access_token": bearer, "expires_in": 300}
            return 400, {"error": "invalid_scope"}

        self.keycloak.on("POST", f"/realms/{fakes.ISSUER_REALM}/protocol/openid-connect/token", issue_token)

    def _verify_bearer(self, bearer: str) -> dict[str, object]:
        caller_id = self.issued_bearers.get(bearer)
        if caller_id is None or caller_id not in self.settings.known_azp:
            raise TokenRejected("unauthorized_client")
        return {"azp": caller_id, "aud": "identity-sync"}

    def _bearer_for(self, client_id: str) -> str:
        return _exchange_client_credentials(self.keycloak.url, client_id, self.client_credentials[client_id])

    def _raw_request(
        self,
        method: str,
        path_with_query: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
        try:
            connection.request(method, path_with_query, body=body, headers=dict(headers or {}))
            response = connection.getresponse()
            raw_bytes = response.read()
            header_map = {key.lower(): header_val for key, header_val in response.getheaders()}
            return response.status, header_map, raw_bytes
        finally:
            connection.close()

    def _deliver_event(
        self,
        *,
        subject: str,
        email: str,
        first_name: str,
        last_name: str,
        event_id: str | None = None,
    ) -> dict[str, object]:
        user_record = {
            **fakes.keycloak_user(subject=subject, email=email),
            "firstName": first_name,
            "lastName": last_name,
        }
        self.keycloak.add_user(user_record, [self.org_alpha])
        if event_id is None:
            self._event_seq += 1
            chosen_event_id = f"cc-p194-event-{self._event_seq}"
        else:
            chosen_event_id = event_id
        timestamp = int(self.now)
        event_payload = {
            "id": chosen_event_id,
            "kind": "user",
            "type": "VERIFY_EMAIL",
            "realm": fakes.ISSUER_REALM,
            "time": timestamp * 1000,
            "user_id": subject,
        }
        raw_body = json.dumps(event_payload).encode("utf-8")
        status, _headers, raw_reply = self._raw_request(
            "POST",
            "/v1/events",
            body=raw_body,
            headers={
                "Content-Type": "application/json",
                "X-Identity-Sync-Timestamp": str(timestamp),
                "X-Identity-Sync-Signature": sign(raw_body, timestamp),
            },
        )
        self.assertEqual(status, 202)
        parsed_reply = json.loads(raw_reply.decode("utf-8"))
        if not isinstance(parsed_reply, dict):
            raise AssertionError("expected JSON object from POST /v1/events")
        return parsed_reply

    def _scrape_metrics(self, *, client_id: str | None = "identity-sync-operator") -> tuple[int, dict[str, str], str]:
        headers: dict[str, str] = {}
        if client_id is not None:
            headers["Authorization"] = f"Bearer {self._bearer_for(client_id)}"
        status, response_headers, raw_bytes = self._raw_request("GET", "/metrics", headers=headers)
        return status, response_headers, raw_bytes.decode("utf-8")

    def test_cc_p194_a_three_undelivered_events_report_open_count_three_oldest_age_and_reconcile_time(self) -> None:
        """CC-P194-A: three undelivered events produce an open count of 3, per-state gauges, oldest age and reconcile timestamp."""
        # Initial scrape on an empty queue: 0 open events, 0 age, 0 reconcile timestamp.
        initial_status, initial_headers, initial_text = self._scrape_metrics()
        self.assertEqual(initial_status, 200)
        self.assertEqual(initial_headers.get("content-type"), "text/plain; version=0.0.4; charset=utf-8")
        self.assertEqual(initial_headers.get("cache-control"), "no-store")
        metrics_schema = CONTRACT["components"]["schemas"]["PrometheusMetrics"]
        self.assertEqual(schema_errors(initial_text, metrics_schema, CONTRACT), [])

        initial_scrape = parse_prometheus_text(initial_text)
        self.assertEqual(
            initial_scrape.type_by_metric,
            {
                "identity_sync_dead_letters": "gauge",
                "identity_sync_dead_letter_oldest_age_seconds": "gauge",
                "identity_sync_reconcile_last_success_timestamp_seconds": "gauge",
            },
        )
        self.assertEqual(initial_scrape.dead_letters_count("failed"), 0)
        self.assertEqual(initial_scrape.dead_letters_count("unknown"), 0)
        self.assertEqual(initial_scrape.open_dead_letters_total(), 0)
        self.assertEqual(initial_scrape.oldest_age_seconds(), 0.0)
        self.assertEqual(initial_scrape.last_reconcile_timestamp_seconds(), 0.0)

        # Three events fail to reach the target: first at t=NOW, second at t=NOW+30, third at t=NOW+75.
        self.tenant_alpha.on("POST", fakes.TENANT_PROVISION, (503, None))
        first_outcome = self._deliver_event(
            subject=FIRST_SUBJECT,
            email="ayse.kaya@company-a.example.test",
            first_name="Ayse",
            last_name="Kaya",
        )
        self.assertEqual(first_outcome["status"], "dead_lettered")

        self.now += 30.0
        second_outcome = self._deliver_event(
            subject=SECOND_SUBJECT,
            email="mehmet.demir@company-a.example.test",
            first_name="Mehmet",
            last_name="Demir",
        )
        self.assertEqual(second_outcome["status"], "dead_lettered")

        self.now += 45.0
        third_outcome = self._deliver_event(
            subject=THIRD_SUBJECT,
            email="zeynep.arslan@company-a.example.test",
            first_name="Zeynep",
            last_name="Arslan",
        )
        self.assertEqual(third_outcome["status"], "dead_lettered")

        # Scrape at t=NOW+120: 3 failed open events, 0 unknown, oldest age = 120 seconds.
        self.now += 45.0
        with self.assertLogs("identity_sync", level="INFO") as captured_logs:
            status_all_failed, _headers, text_all_failed = self._scrape_metrics()

        self.assertEqual(status_all_failed, 200)
        self.assertEqual(schema_errors(text_all_failed, metrics_schema, CONTRACT), [])
        scrape_all_failed = parse_prometheus_text(text_all_failed)
        self.assertEqual(scrape_all_failed.dead_letters_count("failed"), 3)
        self.assertEqual(scrape_all_failed.dead_letters_count("unknown"), 0)
        self.assertEqual(scrape_all_failed.open_dead_letters_total(), 3)
        self.assertEqual(scrape_all_failed.oldest_age_seconds(), 120.0)
        self.assertEqual(scrape_all_failed.last_reconcile_timestamp_seconds(), 0.0)

        # If the third event transitions to `unknown` (e.g. target returns ambiguous 202), per-state counts split 2/1 while open total stays 3.
        self.tenant_alpha.on("POST", fakes.TENANT_PROVISION, (202, {"message": {"status": "queued"}}))
        self.now += 10.0
        resent_third = self._deliver_event(
            subject=THIRD_SUBJECT,
            email="zeynep.arslan@company-a.example.test",
            first_name="Zeynep",
            last_name="Arslan",
            event_id="cc-p194-event-3",
        )
        self.assertEqual(resent_third["status"], "unknown")

        status_mixed, _headers, text_mixed = self._scrape_metrics()
        self.assertEqual(status_mixed, 200)
        scrape_mixed = parse_prometheus_text(text_mixed)
        self.assertEqual(scrape_mixed.dead_letters_count("failed"), 2)
        self.assertEqual(scrape_mixed.dead_letters_count("unknown"), 1)
        self.assertEqual(scrape_mixed.open_dead_letters_total(), 3)
        self.assertEqual(scrape_mixed.oldest_age_seconds(), 130.0)

        # Reconcile preview (dry_run=True) changes no record and keeps last_success_timestamp_seconds at 0.
        self.tenant_alpha.on("POST", fakes.TENANT_PROVISION, fakes.DONE)
        self.keycloak.serve_directory()
        operator_headers = {
            "Authorization": f"Bearer {self._bearer_for('identity-sync-operator')}",
            "Content-Type": "application/json",
        }
        preview_status, _headers, raw_preview = self._raw_request(
            "POST",
            "/v1/reconcile",
            body=json.dumps({"dry_run": True}).encode("utf-8"),
            headers=operator_headers,
        )
        self.assertEqual(preview_status, 200)
        preview_body = json.loads(raw_preview.decode("utf-8"))
        self.assertEqual(parse_prometheus_text(self._scrape_metrics()[2]).last_reconcile_timestamp_seconds(), 0.0)

        # Approved reconcile execution repairs target drift and records the exact Unix timestamp.
        self.now += 20.0
        expected_reconcile_timestamp = self.now
        execute_status, _headers, raw_execute = self._raw_request(
            "POST",
            "/v1/reconcile",
            body=json.dumps(
                {
                    "dry_run": False,
                    "preview_digest": preview_body["preview_digest"],
                    "approval_id": "approval-reconcile-1",
                }
            ).encode("utf-8"),
            headers=operator_headers,
        )
        self.assertEqual(execute_status, 200)
        execute_body = json.loads(raw_execute.decode("utf-8"))
        self.assertTrue(all(action_row["status"] == "done" for action_row in execute_body["results"]))

        after_reconcile = parse_prometheus_text(self._scrape_metrics()[2])
        self.assertEqual(after_reconcile.last_reconcile_timestamp_seconds(), expected_reconcile_timestamp)

        # Approved replay clears all 3 open dead letters; open count and oldest age drop to 0.
        replay_preview_status, _headers, raw_replay_preview = self._raw_request(
            "POST",
            "/v1/dead-letters/replay",
            body=json.dumps({"dry_run": True, "include_unknown": True}).encode("utf-8"),
            headers=operator_headers,
        )
        self.assertEqual(replay_preview_status, 200)
        replay_preview = json.loads(raw_replay_preview.decode("utf-8"))
        replay_exec_status, _headers, _raw_replay_exec = self._raw_request(
            "POST",
            "/v1/dead-letters/replay",
            body=json.dumps(
                {
                    "dry_run": False,
                    "include_unknown": True,
                    "preview_digest": replay_preview["preview_digest"],
                    "approval_id": "approval-replay-1",
                }
            ).encode("utf-8"),
            headers=operator_headers,
        )
        self.assertEqual(replay_exec_status, 200)

        after_replay = parse_prometheus_text(self._scrape_metrics()[2])
        self.assertEqual(after_replay.dead_letters_count("failed"), 0)
        self.assertEqual(after_replay.dead_letters_count("unknown"), 0)
        self.assertEqual(after_replay.open_dead_letters_total(), 0)
        self.assertEqual(after_replay.oldest_age_seconds(), 0.0)
        self.assertEqual(after_replay.last_reconcile_timestamp_seconds(), expected_reconcile_timestamp)

        # Metrics and logs must never expose personal identifiers, emails, names or team names.
        combined_output = "\n".join([text_all_failed, text_mixed, "\n".join(captured_logs.output)])
        for forbidden_fragment in (
            "ayse.kaya",
            "mehmet.demir",
            "zeynep.arslan",
            "Ayse",
            "Mehmet",
            "Zeynep",
            FIRST_SUBJECT,
            SECOND_SUBJECT,
            THIRD_SUBJECT,
            TENANT_ALPHA,
        ):
            self.assertNotIn(forbidden_fragment, combined_output)

    def test_cc_p194_b_unauthenticated_request_gets_401_and_non_operator_callers_get_403(self) -> None:
        """CC-P194-B: missing or invalid credentials get 401; non-operator clients get 403; invalid inputs get 400/405."""
        error_schema = CONTRACT["components"]["schemas"]["Error"]

        # Unauthenticated request -> 401 unauthorized.
        no_token_status, no_token_headers, no_token_raw = self._raw_request("GET", "/metrics")
        no_token_body = json.loads(no_token_raw.decode("utf-8"))
        self.assertEqual(no_token_status, 401)
        self.assertEqual(no_token_headers.get("content-type"), "application/json")
        self.assertEqual(no_token_body, {"error": "unauthorized"})
        self.assertEqual(schema_errors(no_token_body, error_schema, CONTRACT), [])

        # Invalid scheme, unknown bearer, unlisted client, or cookie alongside bearer -> 401.
        operator_bearer = self._bearer_for("identity-sync-operator")
        unlisted_bearer = self._bearer_for("unlisted-client")
        rejected_headers_cases = (
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer invalid-token"},
            {"Authorization": f"Bearer {unlisted_bearer}"},
            {"Authorization": f"Bearer {operator_bearer}", "Cookie": "sid=active"},
        )
        for bad_headers in rejected_headers_cases:
            with self.subTest(headers=sorted(bad_headers.keys())):
                status, _headers, raw_body = self._raw_request("GET", "/metrics", headers=bad_headers)
                parsed_error = json.loads(raw_body.decode("utf-8"))
                self.assertEqual((status, parsed_error), (401, {"error": "unauthorized"}))

        # Valid service clients outside operator_azp -> 403 forbidden.
        for forbidden_client in (f"site-{TENANT_ALPHA}-service", "ai-agent", "press-service"):
            with self.subTest(client_id=forbidden_client):
                status, _headers, raw_body = self._raw_request(
                    "GET",
                    "/metrics",
                    headers={"Authorization": f"Bearer {self._bearer_for(forbidden_client)}"},
                )
                parsed_error = json.loads(raw_body.decode("utf-8"))
                self.assertEqual((status, parsed_error), (403, {"error": "forbidden"}))
                self.assertEqual(schema_errors(parsed_error, error_schema, CONTRACT), [])

        # Unexpected query parameter or body on GET /metrics -> 400 bad_request; POST -> 405 method_not_allowed.
        query_status, _headers, query_raw = self._raw_request(
            "GET",
            "/metrics?state=failed",
            headers={"Authorization": f"Bearer {operator_bearer}"},
        )
        self.assertEqual((query_status, json.loads(query_raw.decode("utf-8"))), (400, {"error": "bad_request"}))

        body_status, _headers, body_raw = self._raw_request(
            "GET",
            "/metrics",
            body=b"{}",
            headers={"Authorization": f"Bearer {operator_bearer}", "Content-Type": "application/json"},
        )
        self.assertEqual((body_status, json.loads(body_raw.decode("utf-8"))), (400, {"error": "bad_request"}))

        post_status, _headers, post_raw = self._raw_request(
            "POST",
            "/metrics",
            body=b"{}",
            headers={"Authorization": f"Bearer {operator_bearer}", "Content-Type": "application/json"},
        )
        self.assertEqual((post_status, json.loads(post_raw.decode("utf-8"))), (405, {"error": "method_not_allowed"}))

    def test_prometheus_alert_rules_cover_backlog_and_stale_events_and_edge_stays_closed(self) -> None:
        """Alert rules evaluate against scraped metric names, and edge proxy templates do not expose /metrics."""
        rules_doc = json.loads(ALERTS_PATH.read_text(encoding="utf-8"))
        alerts_by_name = {
            rule["alert"]: rule
            for group in rules_doc["groups"]
            for rule in group["rules"]
            if "alert" in rule
        }
        self.assertIn("IdentitySyncDeadLetterBacklog", alerts_by_name)
        self.assertIn("IdentitySyncDeadLetterStale", alerts_by_name)

        backlog_rule = alerts_by_name["IdentitySyncDeadLetterBacklog"]
        stale_rule = alerts_by_name["IdentitySyncDeadLetterStale"]
        self.assertIn("identity_sync_dead_letters", backlog_rule["expr"])
        self.assertIn("identity_sync_dead_letter_oldest_age_seconds", stale_rule["expr"])

        stale_match = re.search(r"identity_sync_dead_letter_oldest_age_seconds\s*>\s*([0-9]+)", stale_rule["expr"])
        if stale_match is None:
            self.fail("missing numeric threshold in stale dead-letter alert expression")
        stale_threshold_seconds = float(stale_match.group(1))

        # Scrape live server after 3 failed deliveries older than the stale alert threshold.
        self.tenant_alpha.on("POST", fakes.TENANT_PROVISION, (503, None))
        for index, subject in enumerate((FIRST_SUBJECT, SECOND_SUBJECT, THIRD_SUBJECT), start=1):
            self._deliver_event(
                subject=subject,
                email=f"member{index}@company-a.example.test",
                first_name="Member",
                last_name=f"Number{index}",
            )
        self.now += stale_threshold_seconds + 60.0
        scraped = parse_prometheus_text(self._scrape_metrics()[2])
        self.assertEqual(scraped.open_dead_letters_total(), 3)
        self.assertGreater(scraped.oldest_age_seconds(), stale_threshold_seconds)

        # Edge proxy templates and compose files must never route /metrics or expose identity-sync publicly.
        for template_path in EDGE_CADDY_TEMPLATES:
            template_text = template_path.read_text(encoding="utf-8")
            self.assertNotIn("/metrics", template_text)
            self.assertNotIn("identity-sync", template_text)

    def test_anonymization_pending_is_tracked_in_unknown_metrics_and_dead_letters(self) -> None:
        """Pending tenant owner updates surface as `unknown` with `AnonymizationPending` until settled."""
        issuer = f"{self.keycloak.url}/realms/{fakes.ISSUER_REALM}"
        self.keycloak.add_user(fakes.keycloak_user(subject=FIRST_SUBJECT, email="pending@company-a.example.test"), [self.org_alpha])
        self.press.seed_member(issuer, FIRST_SUBJECT, "pending@company-a.example.test", ORG_ALPHA_ID)
        self.tenant_alpha.seed_user(issuer, FIRST_SUBJECT, "pending@company-a.example.test")
        finish = self.tenant_alpha._defaults[("POST", fakes.TENANT_ANONYMIZE)]
        self.tenant_alpha.on("POST", fakes.TENANT_ANONYMIZE, fakes.frappe_error(409, "AnonymizationPending"))

        press_bearer = self._bearer_for("press-service")
        deletion_body = json.dumps(
            {"issuer": issuer, "subject": FIRST_SUBJECT, "reauthenticated_at": int(self.now) - 5}
        ).encode("utf-8")
        del_status, _headers, del_raw = self._raw_request(
            "POST",
            "/v1/account-deletions",
            body=deletion_body,
            headers={"Authorization": f"Bearer {press_bearer}", "Content-Type": "application/json"},
        )
        self.assertEqual(del_status, 200)
        self.assertEqual(json.loads(del_raw.decode("utf-8"))["status"], "unknown")

        operator_bearer = self._bearer_for("identity-sync-operator")
        list_status, _headers, list_raw = self._raw_request(
            "GET",
            "/v1/dead-letters",
            headers={"Authorization": f"Bearer {operator_bearer}"},
        )
        self.assertEqual(list_status, 200)
        dead_letters = json.loads(list_raw.decode("utf-8"))["dead_letters"]
        self.assertEqual(len(dead_letters), 1)
        self.assertEqual(dead_letters[0]["state"], "unknown")
        self.assertIn("AnonymizationPending", dead_letters[0]["error"])
        self.assertNotIn(FIRST_SUBJECT, list_raw.decode("utf-8"))

        self.now += 3700.0
        pending_scrape = parse_prometheus_text(self._scrape_metrics()[2])
        self.assertEqual(pending_scrape.dead_letters_count("unknown"), 1)
        self.assertEqual(pending_scrape.dead_letters_count("failed"), 0)
        self.assertGreater(pending_scrape.oldest_age_seconds(), 3600.0)

        self.tenant_alpha.on("POST", fakes.TENANT_ANONYMIZE, finish)
        self._deliver_event(
            subject=SECOND_SUBJECT,
            email="next@company-a.example.test",
            first_name="Next",
            last_name="Member",
        )
        settled_scrape = parse_prometheus_text(self._scrape_metrics()[2])
        self.assertEqual(settled_scrape.open_dead_letters_total(), 0)
        self.assertEqual(settled_scrape.oldest_age_seconds(), 0.0)


if __name__ == "__main__":
    unittest.main()
