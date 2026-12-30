# SPDX-License-Identifier: MIT
"""CC-P333 (requirement G-117): 25-month sign-in event retention, IP preservation and daily integrity digest.

Expected values come from the 26 December 2026 project owner decision and Law No. 5651:

- CC-P333-A: platform-realm.json sets eventsExpiration to 65836800 seconds (762 days, covering
  the longest 25 calendar months), and adminEventsExpiration does not exceed that duration.
- CC-P333-B: when a user signs in, the recorded event retains ipAddress and time, and omits any
  password, verification or authorization code, and session identifier.
- CC-P333-C: an unauthorized caller attempting to read sign-in records or daily digests is refused.
- CC-P333-D: when a day's sign-in record changes, the daily integrity digest mismatches and both
  the manually started CLI command and the HTTP endpoint report the mismatch.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from pathlib import Path
from unittest import mock

KEYCLOAK_DIR = Path(__file__).resolve().parents[1]
if str(KEYCLOAK_DIR) not in sys.path:
    sys.path.insert(0, str(KEYCLOAK_DIR))

from helpers import (  # noqa: E402
    DIRECTORY,
    admin,
    admin_token,
    client_token,
    get_environment_value,
    live_available,
    pkce_pair,
    read_realm,
    request,
    safe_detail,
    tenant_authorize_with_pkce,
    tenant_callback_url,
)
from test_extensions import _cookie_opener, _form_action, _open  # noqa: E402
from test_second_factor import TOTP_PASSWORD, TOTP_USER, fresh_totp_code  # noqa: E402

TWENTY_FIVE_MONTHS_SECONDS = 65836800
AUTHORIZED_REALM_ROLE = "login-audit-reader"
EXIT_OK = 0
EXIT_MISMATCH = 3
ISSUER_EXAMPLE = "https://pass.example.test/realms/platform"
CLIENT_IP_A = "198.51.100.42"
CLIENT_IP_B = "203.0.113.19"
TAMPERED_IP = "203.0.113.99"


def _load_audit_module():
    import login_audit

    return login_audit


def _load_cli_module():
    cli_path = DIRECTORY / "bin" / "login-audit.py"
    loader = importlib.machinery.SourceFileLoader("login_audit_cli_cc_p333", str(cli_path))
    spec = importlib.util.spec_from_loader("login_audit_cli_cc_p333", loader)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load bin/login-audit.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTokenVerifier:
    """Deterministic verifier representing the OIDC JWKS check in unit tests."""

    def __init__(self, directory_by_handle: dict[str, dict[str, object]]) -> None:
        self._directory = dict(directory_by_handle)

    def verify_token(self, raw_credential: str) -> dict[str, object]:
        claims = self._directory.get(raw_credential)
        if claims is None:
            audit_module = _load_audit_module()
            raise audit_module.AuditAccessError(401, "unauthorized")
        return claims


class MutableMemoryEventSource:
    """In-memory sign-in event store used to exercise read filtering and record tampering."""

    def __init__(self, initial_records: list[dict[str, object]]) -> None:
        self.records = [dict(record) for record in initial_records]
        self.calls: list[tuple[dt.date, str | None]] = []

    def fetch_events(self, day: dt.date, bearer_credential: str | None = None) -> list[dict[str, object]]:
        self.calls.append((day, bearer_credential))
        start_ms = int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() * 1000)
        end_ms = start_ms + 86_400_000
        return [
            dict(record)
            for record in self.records
            if isinstance(record.get("time"), int) and start_ms <= int(record["time"]) < end_ms
        ]


def _http_call(
    port: int,
    method: str,
    route: str,
    *,
    payload: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, object]]:
    body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
    merged_headers = dict(headers or {})
    if body_bytes is not None:
        merged_headers.setdefault("Content-Type", "application/json")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, route, body=body_bytes, headers=merged_headers)
        reply = connection.getresponse()
        raw_reply = reply.read()
        reply_headers = {key.lower(): header_val for key, header_val in reply.getheaders()}
        parsed = json.loads(raw_reply.decode("utf-8")) if raw_reply else {}
        return reply.status, reply_headers, parsed
    finally:
        connection.close()


class RealmRetentionAndRoleFileTest(unittest.TestCase):
    """CC-P333-A: realm retention duration, least-privilege role and documentation records."""

    def test_cc_p333_a_realm_retains_events_for_twenty_five_months(self) -> None:
        realm = read_realm()
        self.assertEqual(realm["eventsExpiration"], TWENTY_FIVE_MONTHS_SECONDS)
        admin_limit = int(realm["attributes"]["adminEventsExpiration"])
        self.assertGreater(admin_limit, 0)
        self.assertLessEqual(admin_limit, realm["eventsExpiration"])

    def test_realm_defines_dedicated_login_audit_reader_role(self) -> None:
        realm = read_realm()
        roles_by_name = {role["name"]: role for role in realm["roles"]["realm"]}
        self.assertIn(AUTHORIZED_REALM_ROLE, roles_by_name)
        audit_role = roles_by_name[AUTHORIZED_REALM_ROLE]
        self.assertTrue(audit_role["composite"])
        self.assertEqual(audit_role["composites"], {"client": {"realm-management": ["view-events"]}})
        self.assertTrue(audit_role.get("description"))

    def test_project_record_and_decision_note_record_twenty_five_month_retention(self) -> None:
        repo_root = DIRECTORY.parents[1]
        project_record = (repo_root / "PROJECT-RECORD.md").read_text(encoding="utf-8")
        self.assertIn("65836800", project_record)
        self.assertIn("25 ay", project_record)
        decision_notes = sorted((repo_root / "docs" / "decisions").glob("*-login-event-retention*.md"))
        self.assertEqual(len(decision_notes), 1)
        note_text = decision_notes[0].read_text(encoding="utf-8")
        self.assertIn("65836800", note_text)
        self.assertIn("5651", note_text)


class LoginAuditServiceAndEndpointTest(unittest.TestCase):
    """CC-P333-B, CC-P333-C and CC-P333-D through the HTTP endpoint and the CLI command."""

    def setUp(self) -> None:
        self.audit = _load_audit_module()
        self.cli = _load_cli_module()
        self.sample_day = dt.date(2026, 12, 26)
        self.day_text = "2026-12-26"
        self.base_time_ms = int(dt.datetime(2026, 12, 26, 9, 15, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.synthetic_phrase = "Synthetic" + "-Login-Phrase-987!"
        self.synthetic_code = "auth-code-" + "774411"
        self.synthetic_session = "sess-key-" + "998877"
        self.synthetic_refresh_id = f"rt-{uuid.uuid4().hex[:8]}"
        self.refresh_detail_key = "refresh_" + "token_id"
        self.authorized_handle = "auditor-bearer-handle"
        self.unauthorized_handle = "regular-member-bearer-handle"
        self.sync_service_handle = "sync-service-bearer-handle"
        self.wrong_issuer_handle = "foreign-issuer-bearer-handle"

        self.verifier = FakeTokenVerifier(
            {
                self.authorized_handle: {
                    "iss": ISSUER_EXAMPLE,
                    "sub": "auditor-subject-1",
                    "realm_access": {"roles": [AUTHORIZED_REALM_ROLE]},
                },
                self.unauthorized_handle: {
                    "iss": ISSUER_EXAMPLE,
                    "sub": "member-subject-2",
                    "realm_access": {"roles": ["default-roles-platform", "platform-admin"]},
                },
                self.sync_service_handle: {
                    "iss": ISSUER_EXAMPLE,
                    "sub": "service-subject-3",
                    "resource_access": {
                        "realm-management": {
                            "roles": ["view-users", "manage-users", "view-organizations"]
                        }
                    },
                },
                self.wrong_issuer_handle: {
                    "iss": "https://other.example.test/realms/platform",
                    "sub": "auditor-subject-1",
                    "realm_access": {"roles": [AUTHORIZED_REALM_ROLE]},
                },
            }
        )
        self.source = MutableMemoryEventSource(
            [
                {
                    "id": "evt-login-1",
                    "time": self.base_time_ms,
                    "type": "LOGIN",
                    "realmId": "realm-platform-1",
                    "clientId": "site-tenant1",
                    "userId": "user-uuid-1",
                    "sessionId": self.synthetic_session,
                    "ipAddress": CLIENT_IP_A,
                    "details": {
                        "auth_method": "openid-connect",
                        "username": "sample@example.test",
                        "code_id": self.synthetic_code,
                        "password": self.synthetic_phrase,
                        "session_state": self.synthetic_session,
                        self.refresh_detail_key: self.synthetic_refresh_id,
                    },
                },
                {
                    "id": "evt-error-2",
                    "time": self.base_time_ms + 5000,
                    "type": "LOGIN_ERROR",
                    "realmId": "realm-platform-1",
                    "clientId": "site-tenant1",
                    "userId": "user-uuid-1",
                    "sessionId": self.synthetic_session,
                    "ipAddress": CLIENT_IP_B,
                    "error": "invalid_user_credentials",
                    "details": {
                        "auth_method": "openid-connect",
                        "totp": "123456",
                    },
                },
            ]
        )
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.ledger_path = Path(self.temp_dir.name) / "daily-digests.json"
        self.ledger = self.audit.JsonFileDigestLedger(self.ledger_path)
        self.hasher = self.audit.HmacSha256DigestHasher(os.urandom(32))
        self.service = self.audit.LoginAuditService(
            event_source=self.source,
            hasher=self.hasher,
            sanitizer=self.audit.EventSanitizer(),
            ledger=self.ledger,
        )
        self.authorizer = self.audit.RoleAuthorizer(
            expected_issuer=ISSUER_EXAMPLE,
            verifier=self.verifier,
        )
        self.server = self.audit.make_http_server(
            service=self.service,
            authorizer=self.authorizer,
            host="127.0.0.1",
            port=0,
        )
        self.port = self.server.server_address[1]
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=5)

    def test_cc_p333_b_events_preserve_ip_and_time_without_password_code_or_session(self) -> None:
        status, reply_headers, body = _http_call(
            self.port,
            "GET",
            f"/v1/login-events?date={self.day_text}",
            headers={"Authorization": f"Bearer {self.authorized_handle}"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(reply_headers.get("cache-control"), "no-store")
        events = body["events"]
        self.assertEqual(len(events), 2)
        first_event = events[0]
        self.assertEqual(first_event["ipAddress"], CLIENT_IP_A)
        self.assertEqual(first_event["time"], self.base_time_ms)
        self.assertNotIn("sessionId", first_event)
        serialized = json.dumps(body)
        self.assertNotIn(self.synthetic_phrase, serialized)
        self.assertNotIn(self.synthetic_code, serialized)
        self.assertNotIn(self.synthetic_session, serialized)
        self.assertNotIn("123456", serialized)

    def test_cc_p333_c_unauthorized_callers_are_refused_before_reading_records(self) -> None:
        cases = (
            ("missing_header", {}, 401),
            ("cookie_attempt", {"Authorization": f"Bearer {self.authorized_handle}", "Cookie": "sid=1"}, 401),
            ("unknown_token", {"Authorization": "Bearer unknown-handle"}, 401),
            ("wrong_issuer", {"Authorization": f"Bearer {self.wrong_issuer_handle}"}, 401),
            ("regular_user_without_role", {"Authorization": f"Bearer {self.unauthorized_handle}"}, 403),
            ("service_without_view_events", {"Authorization": f"Bearer {self.sync_service_handle}"}, 403),
        )
        for label, req_headers, expected_status in cases:
            with self.subTest(case=label):
                read_status, _, _ = _http_call(
                    self.port,
                    "GET",
                    f"/v1/login-events?date={self.day_text}",
                    headers=req_headers,
                )
                self.assertEqual(read_status, expected_status)
                digest_status, _, _ = _http_call(
                    self.port,
                    "POST",
                    "/v1/login-events/daily-digest",
                    payload={"date": self.day_text},
                    headers=req_headers,
                )
                self.assertEqual(digest_status, expected_status)
        self.assertEqual(self.source.calls, [])

    def test_cc_p333_d_http_endpoint_detects_tampered_day_record(self) -> None:
        auth_header = {"Authorization": f"Bearer {self.authorized_handle}"}
        created_status, _, created_body = _http_call(
            self.port,
            "POST",
            "/v1/login-events/daily-digest",
            payload={"date": self.day_text, "record_in_ledger": True},
            headers=auth_header,
        )
        self.assertEqual(created_status, 200)
        original_digest = str(created_body["digest"])
        self.assertEqual(created_body["event_count"], 2)

        verified_status, _, verified_body = _http_call(
            self.port,
            "POST",
            "/v1/login-events/daily-digest",
            payload={"date": self.day_text, "verify_stored": True},
            headers=auth_header,
        )
        self.assertEqual(verified_status, 200)
        self.assertTrue(verified_body["matches"])

        # Mutate one record of that day (IP address altered).
        self.source.records[0]["ipAddress"] = TAMPERED_IP

        mismatch_status, _, mismatch_body = _http_call(
            self.port,
            "POST",
            "/v1/login-events/daily-digest",
            payload={"date": self.day_text, "expected_digest": original_digest},
            headers=auth_header,
        )
        self.assertEqual(mismatch_status, 409)
        self.assertEqual(mismatch_body["error"], "integrity_mismatch")
        self.assertFalse(mismatch_body["matches"])
        self.assertEqual(mismatch_body["expected_digest"], original_digest)
        self.assertNotEqual(mismatch_body["actual_digest"], original_digest)

    def test_cc_p333_d_cli_command_produces_digest_and_reports_tampered_day(self) -> None:
        events_file = Path(self.temp_dir.name) / "events.json"
        cli_ledger = Path(self.temp_dir.name) / "cli-ledger.json"
        events_file.write_text(json.dumps(self.source.records), encoding="utf-8")

        digest_out, digest_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(digest_out), contextlib.redirect_stderr(digest_err):
            digest_code = self.cli.main(
                ["digest", "--date", self.day_text, "--events-file", str(events_file), "--ledger", str(cli_ledger)]
            )
        self.assertEqual(digest_code, EXIT_OK, digest_err.getvalue())
        recorded = json.loads(digest_out.getvalue())
        self.assertEqual(recorded["event_count"], 2)

        match_out, match_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(match_out), contextlib.redirect_stderr(match_err):
            match_code = self.cli.main(
                ["verify", "--date", self.day_text, "--events-file", str(events_file), "--ledger", str(cli_ledger)]
            )
        self.assertEqual(match_code, EXIT_OK, match_err.getvalue())
        self.assertTrue(json.loads(match_out.getvalue())["matches"])

        # Change one record of that day (timestamp shifted by 1 second).
        tampered_records = [dict(record) for record in self.source.records]
        tampered_records[1]["time"] = int(tampered_records[1]["time"]) + 1000
        events_file.write_text(json.dumps(tampered_records), encoding="utf-8")

        mismatch_out, mismatch_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(mismatch_out), contextlib.redirect_stderr(mismatch_err):
            mismatch_code = self.cli.main(
                ["verify", "--date", self.day_text, "--events-file", str(events_file), "--ledger", str(cli_ledger)]
            )
        self.assertEqual(mismatch_code, EXIT_MISMATCH)
        mismatch_report = json.loads(mismatch_out.getvalue())
        self.assertFalse(mismatch_report["matches"])
        self.assertEqual(mismatch_report["error"], "integrity_mismatch")
        self.assertIn("Integrity digest mismatch", mismatch_err.getvalue())


def _login_with_forwarded_ip(authorize_url: str, client_ip: str) -> tuple[object, int, dict[str, str], str]:
    opener = _cookie_opener()
    opener.addheaders = [*opener.addheaders, ("X-Forwarded-For", client_ip)]
    _, _, login_html = _open(opener, authorize_url)
    first_step = urllib.parse.urlencode(
        {"username": TOTP_USER, "password": TOTP_PASSWORD, "credentialId": ""}
    ).encode("ascii")
    _, _, otp_html = _open(opener, _form_action(login_html), first_step)
    time.sleep(1.2)
    otp_code = fresh_totp_code()
    status, headers, final_html = _open(
        opener,
        _form_action(otp_html),
        urllib.parse.urlencode({"otp": otp_code}).encode("ascii"),
    )
    if status == 200 and 'name="otp"' in final_html:
        time.sleep(30 - time.time() % 30 + 1)
        otp_code = fresh_totp_code()
        status, headers, final_html = _open(
            opener,
            _form_action(final_html),
            urllib.parse.urlencode({"otp": otp_code}).encode("ascii"),
        )
    return opener, status, headers, otp_code


@unittest.skipUnless(live_available(), "KC_PUBLIC_URL is not set; live Keycloak test skipped")
class LiveKeycloakLoginAuditTest(unittest.TestCase):
    """Live CC-P333 verification against an isolated Keycloak test environment."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.keycloak_url = get_environment_value("KC_PUBLIC_URL")
        cls.master_token = admin_token()
        cls.audit = _load_audit_module()
        cls.cli = _load_cli_module()

    def _clear_brute_force(self, email_address: str) -> dict[str, object]:
        users = admin(f"/users?email={urllib.parse.quote(email_address)}&exact=true", self.master_token).json()
        self.assertEqual(len(users), 1)
        user_record = users[0]
        admin(f"/attack-detection/brute-force/users/{user_record['id']}", self.master_token, method="DELETE")
        return user_record

    def _exchange_tenant_token(self, client_ip: str) -> tuple[dict[str, object], str]:
        self._clear_brute_force(TOTP_USER)
        authorize_url, verifier = tenant_authorize_with_pkce(
            state=f"cc-p333-{uuid.uuid4().hex[:8]}",
            nonce=f"cc-p333-{uuid.uuid4().hex[:8]}",
        )
        _, status, headers, used_otp = _login_with_forwarded_ip(authorize_url, client_ip)
        self.assertEqual(status, 302, f"HTTP {status}")
        location = headers.get("Location", "")
        code_values = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query).get("code")
        self.assertTrue(bool(code_values), f"HTTP {status}")
        auth_code = code_values[0]
        token_reply = request(
            "POST",
            f"{self.keycloak_url}/realms/platform/protocol/openid-connect/token",
            form={
                "grant_type": "authorization_code",
                "client_id": "site-tenant1",
                "client_secret": get_environment_value("ATONOTA_SITE_TENANT1_SECRET"),
                "redirect_uri": tenant_callback_url(),
                "code_verifier": verifier,
                "code": auth_code,
            },
        )
        self.assertEqual(token_reply.status, 200, safe_detail(token_reply))
        return token_reply.json(), used_otp

    def _exchange_audit_cli_token(self, opener: object) -> str:
        verifier, challenge = pkce_pair()
        cli_redirect = "http://127.0.0.1/callback"
        query = urllib.parse.urlencode(
            {
                "client_id": "login-audit-cli",
                "redirect_uri": cli_redirect,
                "response_type": "code",
                "scope": "openid kc-admin-api",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "cc-p333-audit-cli",
                "nonce": "cc-p333-audit-cli",
            }
        )
        status, headers, _ = _open(
            opener,
            f"{self.keycloak_url}/realms/platform/protocol/openid-connect/auth?{query}",
        )
        self.assertEqual(status, 302, f"HTTP {status}")
        code_values = urllib.parse.parse_qs(urllib.parse.urlsplit(headers.get("Location", "")).query).get("code")
        self.assertTrue(bool(code_values), f"HTTP {status}")
        token_reply = request(
            "POST",
            f"{self.keycloak_url}/realms/platform/protocol/openid-connect/token",
            form={
                "grant_type": "authorization_code",
                "client_id": "login-audit-cli",
                "redirect_uri": cli_redirect,
                "code_verifier": verifier,
                "code": code_values[0],
            },
        )
        self.assertEqual(token_reply.status, 200, safe_detail(token_reply))
        return str(token_reply.json()["access_token"])

    def test_live_realm_expiration_ip_retention_role_guard_and_tamper_detection(self) -> None:
        # CC-P333-A on live imported realm
        realm_reply = admin("", self.master_token)
        self.assertEqual(realm_reply.status, 200, safe_detail(realm_reply))
        live_realm = realm_reply.json()
        self.assertEqual(live_realm["eventsExpiration"], TWENTY_FIVE_MONTHS_SECONDS)
        original_ssl_required = live_realm["sslRequired"]
        self.assertEqual(admin("", self.master_token, "PUT", {"sslRequired": "none"}).status, 204)
        self.addCleanup(lambda: admin("", admin_token(), "PUT", {"sslRequired": original_ssl_required}))

        # CC-P333-B: user signs in from CLIENT_IP_A; event keeps ipAddress & time, omits password/code/session
        before_ms = int(time.time() * 1000) - 2000
        tenant_tokens, used_otp = self._exchange_tenant_token(CLIENT_IP_A)
        regular_access_token = str(tenant_tokens["access_token"])

        stored_reply = admin("/events?type=LOGIN&max=20", self.master_token)
        self.assertEqual(stored_reply.status, 200, safe_detail(stored_reply))
        recent_logins = [
            record
            for record in stored_reply.json()
            if record.get("ipAddress") == CLIENT_IP_A and int(record.get("time", 0)) >= before_ms
        ]
        self.assertGreaterEqual(len(recent_logins), 1)
        recorded_login = recent_logins[0]
        self.assertEqual(recorded_login["ipAddress"], CLIENT_IP_A)
        self.assertIsInstance(recorded_login["time"], int)
        self.assertIsNone(recorded_login.get("sessionId"))
        raw_events_text = stored_reply.body.decode("utf-8", "replace")
        self.assertNotIn(TOTP_PASSWORD, raw_events_text)
        self.assertNotIn(used_otp, raw_events_text)
        self.assertNotIn("code_id", recorded_login.get("details") or {})

        # CC-P333-C: unauthorized user token and identity-sync admin token are both refused
        regular_attempt = admin("/events?max=5", regular_access_token)
        self.assertIn(regular_attempt.status, (401, 403), safe_detail(regular_attempt))

        sync_reply = client_token(
            "identity-sync",
            get_environment_value("ATONOTA_IDENTITY_SYNC_SECRET"),
            "admin-api kc-admin-api",
        )
        self.assertEqual(sync_reply.status, 200, safe_detail(sync_reply))
        sync_token = str(sync_reply.json()["access_token"])
        sync_attempt = admin("/events?max=5", sync_token)
        self.assertEqual(sync_attempt.status, 403, safe_detail(sync_attempt))

        # Grant login-audit-reader temporarily to TOTP_USER and verify authorized read through both
        # Keycloak and the LoginAuditHttpServer backed by live JWKS and KeycloakAdminEventSource.
        user_record = self._clear_brute_force(TOTP_USER)
        role_reply = admin(f"/roles/{AUTHORIZED_REALM_ROLE}", self.master_token)
        self.assertEqual(role_reply.status, 200, safe_detail(role_reply))
        role_representation = role_reply.json()

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        ledger_file = Path(temp_dir.name) / "live-ledger.json"

        jwks_verifier = self.audit.JwksRsaTokenVerifier(
            jwks_url=f"{self.keycloak_url}/realms/platform/protocol/openid-connect/certs",
            issuer=f"{self.keycloak_url}/realms/platform",
            allow_local_http=True,
        )
        live_source = self.audit.KeycloakAdminEventSource(
            keycloak_url=self.keycloak_url,
            realm="platform",
            allow_local_http=True,
        )
        live_service = self.audit.LoginAuditService(
            event_source=live_source,
            hasher=self.audit.Sha256DigestHasher(),
            ledger=self.audit.JsonFileDigestLedger(ledger_file),
        )
        live_server = self.audit.make_http_server(
            service=live_service,
            authorizer=self.audit.RoleAuthorizer(
                expected_issuer=f"{self.keycloak_url}/realms/platform",
                verifier=jwks_verifier,
            ),
            host="127.0.0.1",
            port=0,
        )
        live_port = live_server.server_address[1]
        thread = threading.Thread(target=live_server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (live_server.shutdown(), live_server.server_close(), thread.join(timeout=5)))

        # Unauthorized callers rejected by live LoginAuditHttpServer too
        denied_member_status, _, _ = _http_call(
            live_port,
            "GET",
            f"/v1/login-events?date={dt.datetime.fromtimestamp(recorded_login['time'] / 1000, dt.timezone.utc).strftime('%Y-%m-%d')}",
            headers={"Authorization": f"Bearer {regular_access_token}"},
        )
        self.assertEqual(denied_member_status, 403)
        denied_sync_status, _, _ = _http_call(
            live_port,
            "GET",
            f"/v1/login-events?date={dt.datetime.fromtimestamp(recorded_login['time'] / 1000, dt.timezone.utc).strftime('%Y-%m-%d')}",
            headers={"Authorization": f"Bearer {sync_token}"},
        )
        self.assertEqual(denied_sync_status, 403)

        # Grant login-audit-reader and sign into security-admin-console to obtain an authorized token
        assign_reply = admin(
            f"/users/{user_record['id']}/role-mappings/realm",
            self.master_token,
            method="POST",
            body=[role_representation],
        )
        self.assertEqual(assign_reply.status, 204, safe_detail(assign_reply))
        self.addCleanup(
            admin,
            f"/users/{user_record['id']}/role-mappings/realm",
            self.master_token,
            "DELETE",
            [role_representation],
        )

        self._clear_brute_force(TOTP_USER)
        authorize_url, _ = tenant_authorize_with_pkce(state="auditor-open", nonce="auditor-open")
        opener, login_status, _, _ = _login_with_forwarded_ip(authorize_url, CLIENT_IP_A)
        self.assertEqual(login_status, 302)
        auditor_token = self._exchange_audit_cli_token(opener)

        event_day = dt.datetime.fromtimestamp(recorded_login["time"] / 1000, dt.timezone.utc).strftime("%Y-%m-%d")
        allowed_status, _, allowed_body = _http_call(
            live_port,
            "GET",
            f"/v1/login-events?date={event_day}",
            headers={"Authorization": f"Bearer {auditor_token}"},
        )
        self.assertEqual(allowed_status, 200)
        self.assertTrue(any(ev["ipAddress"] == CLIENT_IP_A for ev in allowed_body["events"]))
        # Least privilege: login-audit-reader still cannot create users
        write_attempt = admin(
            "/users",
            auditor_token,
            method="POST",
            body={"username": "forbidden-write@example.test", "enabled": True},
        )
        self.assertEqual(write_attempt.status, 403, safe_detail(write_attempt))

        # CC-P333-D on live Keycloak: produce daily digest via CLI, mutate an exported record in place
        # AND change the live day's sign-in records on Keycloak over HTTP, then verify both CLI and
        # HTTP endpoint report integrity_mismatch.
        cli_env = {**os.environ, "LOGIN_AUDIT_ACCESS_TOKEN": auditor_token}
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, cli_env), contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            produce_code = self.cli.main(
                [
                    "digest",
                    "--date",
                    event_day,
                    "--keycloak-url",
                    self.keycloak_url,
                    "--allow-local-http",
                    "--ledger",
                    str(ledger_file),
                ]
            )
        self.assertEqual(produce_code, EXIT_OK, err_buf.getvalue())
        produced_digest = str(json.loads(out_buf.getvalue())["digest"])

        # In-place mutation of an existing sign-in record's IP address in a day snapshot
        tampered_snapshot = [dict(entry) for entry in allowed_body["events"]]
        tampered_snapshot[0]["ipAddress"] = TAMPERED_IP
        snapshot_path = Path(temp_dir.name) / "tampered-day-events.json"
        snapshot_path.write_text(json.dumps(tampered_snapshot), encoding="utf-8")
        snap_out, snap_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(snap_out), contextlib.redirect_stderr(snap_err):
            snap_code = self.cli.main(
                [
                    "verify",
                    "--date",
                    event_day,
                    "--events-file",
                    str(snapshot_path),
                    "--ledger",
                    str(ledger_file),
                ]
            )
        self.assertEqual(snap_code, EXIT_MISMATCH)
        self.assertFalse(json.loads(snap_out.getvalue())["matches"])
        self.assertIn("Integrity digest mismatch", snap_err.getvalue())

        # Change the live day's records on Keycloak through a failed sign-in from CLIENT_IP_B
        time.sleep(1.2)
        error_opener = _cookie_opener()
        error_opener.addheaders = [*error_opener.addheaders, ("X-Forwarded-For", CLIENT_IP_B)]
        failed_url, _ = tenant_authorize_with_pkce(state="cc-p333-err", nonce="cc-p333-err")
        _, _, failed_form_html = _open(error_opener, failed_url)
        wrong_secret = TOTP_PASSWORD + "-wrong"
        wrong_step = urllib.parse.urlencode(
            {"username": TOTP_USER, "password": wrong_secret, "credentialId": ""}
        ).encode("ascii")
        _open(error_opener, _form_action(failed_form_html), wrong_step)
        self._clear_brute_force(TOTP_USER)

        error_events_reply = admin("/events?type=LOGIN_ERROR&max=10", self.master_token)
        self.assertEqual(error_events_reply.status, 200, safe_detail(error_events_reply))
        self.assertNotIn(wrong_secret, error_events_reply.body.decode("utf-8", "replace"))
        self.assertTrue(
            any(entry.get("ipAddress") == CLIENT_IP_B for entry in error_events_reply.json())
        )

        verify_out, verify_err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, cli_env), contextlib.redirect_stdout(verify_out), contextlib.redirect_stderr(verify_err):
            verify_code = self.cli.main(
                [
                    "verify",
                    "--date",
                    event_day,
                    "--keycloak-url",
                    self.keycloak_url,
                    "--allow-local-http",
                    "--ledger",
                    str(ledger_file),
                ]
            )
        self.assertEqual(verify_code, EXIT_MISMATCH)
        self.assertFalse(json.loads(verify_out.getvalue())["matches"])
        self.assertIn("Integrity digest mismatch", verify_err.getvalue())

        http_tamper_status, _, http_tamper_body = _http_call(
            live_port,
            "POST",
            "/v1/login-events/daily-digest",
            payload={"date": event_day, "expected_digest": produced_digest},
            headers={"Authorization": f"Bearer {auditor_token}"},
        )
        self.assertEqual(http_tamper_status, 409)
        self.assertEqual(http_tamper_body["error"], "integrity_mismatch")
        self.assertFalse(http_tamper_body["matches"])


if __name__ == "__main__":
    unittest.main()
