# SPDX-License-Identifier: MIT
"""CC-P186: append completed account deletions to an external deletion ledger and replay them.

Acceptance criteria:
- CC-P186-A: deleting an account appends a single line to the deletion ledger file outside the
  SQLite database. Each line holds only `issuer`, `subject`, `team` and `deleted_at`, carries no
  email, and existing lines are never deleted or modified.
- CC-P186-B: when an older database backup (and older Keycloak/Press/tenant state) is restored and
  `replay-deletions` runs for a given `since` timestamp (preview first, then approved execution),
  accounts deleted at or after `since` are deleted again while earlier entries stay untouched.
- CC-P186-C: running `replay-deletions` a second time with the same ledger changes nothing on any
  target, in the database, or in the ledger file.

The suite exercises both the CLI command (`replay-deletions`) and its operator-only HTTP endpoint
(`POST /v1/deletions/replay`) over loopback HTTP against FakeKeycloak, FakePress and FakeTenant
servers using synthetic accounts.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
import os
import pathlib
import shutil
import tempfile
import threading
import unittest
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from identity_sync import cli
from identity_sync.app import build_app
from identity_sync.auth import TokenRejected
from identity_sync.config import ConfigError, Settings, load_settings
from identity_sync.mapping import Tenant
from identity_sync.server import make_server

from . import fakes
from .contract_tools import load_yaml, schema_errors
from .test_server import NOW, sign

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
CONTRACT = load_yaml((REPO_ROOT / "contracts" / "identity_sync.openapi.yaml").read_text(encoding="utf-8"))

TEAM_ALPHA = "company-a"
TEAM_BETA = "company-b"
ORG_ALPHA_ID = "22222222-2222-4222-8222-222222222222"
ORG_BETA_ID = "33333333-3333-4333-8333-333333333333"
EARLY_MEMBER_ID = "11111111-1111-4111-8111-111111111111"
POST_RESTORE_MEMBER_ID = "44444444-4444-4444-8444-444444444444"
UNFINISHED_MEMBER_ID = "55555555-5555-4555-8555-555555555555"
SECOND_TEAM_MEMBER_ID = "66666666-6666-4666-8666-666666666666"


def _exchange_bearer(keycloak_url: str, client_id: str, client_credential: str) -> str:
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


class DeletionLedgerReplayTest(unittest.TestCase):
    def setUp(self) -> None:
        self.workdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.workdir.cleanup)
        self.db_dir = os.path.join(self.workdir.name, "db")
        self.ledger_dir = os.path.join(self.workdir.name, "ledger")
        os.makedirs(self.db_dir, exist_ok=True)
        os.makedirs(self.ledger_dir, exist_ok=True)
        self.db_path = os.path.join(self.db_dir, "identity_sync.sqlite3")
        self.ledger_path = os.path.join(self.ledger_dir, "deletion_ledger.jsonl")
        self.snapshot_db_path = os.path.join(self.workdir.name, "snapshot.sqlite3")

        self.keycloak = fakes.FakeKeycloak()
        self.press = fakes.FakePress()
        self.tenant_alpha = fakes.FakeTenant()
        self.tenant_beta = fakes.FakeTenant()
        for fake_server in (self.keycloak, self.press, self.tenant_alpha, self.tenant_beta):
            self.addCleanup(fake_server.close)

        self.press.teams[ORG_ALPHA_ID] = {"name": TEAM_ALPHA, "members": set()}
        self.press.teams[ORG_BETA_ID] = {"name": TEAM_BETA, "members": set()}
        self.org_alpha = self.keycloak.add_organization(ORG_ALPHA_ID, TEAM_ALPHA)
        self.org_beta = self.keycloak.add_organization(ORG_BETA_ID, TEAM_BETA)

        self.client_credentials = {
            "identity-sync": uuid4().hex,
            "press-service": uuid4().hex,
            f"site-{TEAM_ALPHA}-service": uuid4().hex,
            f"site-{TEAM_BETA}-service": uuid4().hex,
            "ai-agent": uuid4().hex,
            "identity-sync-operator": uuid4().hex,
            "unlisted-client": uuid4().hex,
        }
        self.issued_bearers: dict[str, str] = {}
        self._install_keycloak_token_endpoint()

        self.tenants = (
            Tenant(name=TEAM_ALPHA, base_url=self.tenant_alpha.url, organization=TEAM_ALPHA),
            Tenant(name=TEAM_BETA, base_url=self.tenant_beta.url, organization=TEAM_BETA),
        )
        site_clients = frozenset({f"site-{TEAM_ALPHA}-service", f"site-{TEAM_BETA}-service"})
        self.settings = Settings(
            keycloak_public_url=self.keycloak.url,
            realm=fakes.ISSUER_REALM,
            client_id="identity-sync",
            client_secret=self.client_credentials["identity-sync"],
            press_url=self.press.url,
            tenants=self.tenants,
            webhook_secret=fakes.WEBHOOK_SECRET,
            db_path=self.db_path,
            deletion_ledger_path=self.ledger_path,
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
        fakes.without_repeat_spacing(self)
        self._start_live_server()

    def _start_live_server(self) -> None:
        self.app = build_app(self.settings, sleep=self.sleeps.append, clock=lambda: self.now)
        self.httpd = make_server(
            self.app,
            self._verify_bearer,
            host="127.0.0.1",
            port=0,
            request_timeout=2.0,
            clock=lambda: self.now,
        )
        self._server_thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._server_thread.start()
        self.port = self.httpd.server_address[1]
        self.addCleanup(self._stop_live_server)

    def _stop_live_server(self) -> None:
        if getattr(self, "httpd", None) is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self._server_thread.join(5)
            self.httpd = None
        if getattr(self, "app", None) is not None:
            self.app.close()
            self.app = None

    def _restart_live_server(self) -> None:
        self._stop_live_server()
        self._start_live_server()

    def _cli_env(self) -> dict[str, str]:
        return {
            "IDENTITY_SYNC_KEYCLOAK_PUBLIC_URL": self.keycloak.url,
            "IDENTITY_SYNC_CLIENT_SECRET": self.client_credentials["identity-sync"],
            "IDENTITY_SYNC_PRESS_URL": self.press.url,
            "IDENTITY_SYNC_TENANTS": json.dumps(
                [
                    {"name": configured.name, "base_url": configured.base_url, "organization": configured.organization}
                    for configured in self.tenants
                ]
            ),
            "IDENTITY_SYNC_WEBHOOK_SECRET": fakes.WEBHOOK_SECRET,
            "IDENTITY_SYNC_DB": self.db_path,
            "IDENTITY_SYNC_DELETION_LEDGER": self.ledger_path,
            "IDENTITY_SYNC_DIGEST_KEY": fakes.DIGEST_KEY,
            "IDENTITY_SYNC_REALM_ID": fakes.REALM_ID,
            "IDENTITY_SYNC_EXECUTE_AZP": f"site-{TEAM_ALPHA}-service, site-{TEAM_BETA}-service",
            "IDENTITY_SYNC_SESSION_AZP": f"site-{TEAM_ALPHA}-service, site-{TEAM_BETA}-service",
            "IDENTITY_SYNC_PREVIEW_AZP": "ai-agent",
            "IDENTITY_SYNC_OPERATOR_AZP": "identity-sync-operator",
        }

    def _run_cli(self, *arguments: str) -> tuple[int, object, str]:
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            exit_code = cli.main(list(arguments), env=self._cli_env())
        parsed_out = json.loads(stdout_buf.getvalue() or "null")
        return exit_code, parsed_out, stderr_buf.getvalue()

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
        return _exchange_bearer(self.keycloak.url, client_id, self.client_credentials[client_id])

    def _http_request(
        self,
        method: str,
        path_with_query: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, object]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
        try:
            connection.request(method, path_with_query, body=body, headers=dict(headers or {}))
            response = connection.getresponse()
            raw_bytes = response.read()
            return response.status, json.loads(raw_bytes.decode("utf-8") or "null")
        finally:
            connection.close()

    def _sync_member(
        self,
        *,
        subject: str,
        email: str,
        first_name: str,
        last_name: str,
        organization: dict[str, object],
    ) -> None:
        user_record = {
            **fakes.keycloak_user(subject=subject, email=email),
            "firstName": first_name,
            "lastName": last_name,
        }
        self.keycloak.add_user(user_record, [organization])
        self._event_seq += 1
        timestamp = int(self.now) - 50 + self._event_seq
        event_payload = {
            "id": f"sync-{self._event_seq}",
            "kind": "user",
            "type": "VERIFY_EMAIL",
            "realm": fakes.ISSUER_REALM,
            "time": timestamp * 1000,
            "user_id": subject,
        }
        raw_body = json.dumps(event_payload).encode("utf-8")
        status, reply_body = self._http_request(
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
        self.assertEqual(reply_body["status"], "processed")

    def _delete_member(self, subject: str) -> dict[str, object]:
        bearer = self._bearer_for("press-service")
        payload = {
            "issuer": self.settings.issuer,
            "subject": subject,
            "reauthenticated_at": int(self.now) - 5,
        }
        status, reply_body = self._http_request(
            "POST",
            "/v1/account-deletions",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        if not isinstance(reply_body, dict):
            raise AssertionError("expected JSON object from /v1/account-deletions")
        return reply_body

    def _post_replay_deletions(
        self, payload: dict[str, object], *, client_id: str | None = "identity-sync-operator"
    ) -> tuple[int, object]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if client_id is not None:
            headers["Authorization"] = f"Bearer {self._bearer_for(client_id)}"
        return self._http_request("POST", "/v1/deletions/replay", body=json.dumps(payload).encode("utf-8"), headers=headers)

    def _read_raw_ledger_lines(self) -> list[str]:
        if not os.path.exists(self.ledger_path):
            return []
        with open(self.ledger_path, encoding="utf-8") as ledger_handle:
            return ledger_handle.read().splitlines()

    def _external_write_count(self) -> int:
        keycloak_writes = [
            req for req in self.keycloak.requests if req.method != "GET" and "/admin/" in req.path
        ]
        return len(self.press.writes() + self.tenant_alpha.writes() + self.tenant_beta.writes() + keycloak_writes)

    def test_cc_p186_a_completed_deletion_appends_single_line_without_email(self) -> None:
        """CC-P186-A: a completed account deletion appends one append-only line outside SQLite without email."""
        self.assertNotEqual(os.path.abspath(self.ledger_path), os.path.abspath(self.db_path))
        self.assertNotEqual(os.path.dirname(self.ledger_path), os.path.dirname(self.db_path))

        self._sync_member(
            subject=EARLY_MEMBER_ID,
            email="elif.yilmaz@company-a.example.test",
            first_name="Elif",
            last_name="Yilmaz",
            organization=self.org_alpha,
        )
        self._sync_member(
            subject=UNFINISHED_MEMBER_ID,
            email="yarim.kalan@company-a.example.test",
            first_name="Yarim",
            last_name="Kalan",
            organization=self.org_alpha,
        )

        # An unfinished deletion must not write any line to the deletion ledger.
        self.tenant_alpha.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        unfinished_reply = self._delete_member(UNFINISHED_MEMBER_ID)
        self.assertEqual(unfinished_reply["status"], "dead_lettered")
        self.assertEqual(self._read_raw_ledger_lines(), [])
        self.tenant_alpha.on("POST", fakes.TENANT_ANONYMIZE, fakes.DONE)

        completed_reply = self._delete_member(EARLY_MEMBER_ID)
        self.assertEqual(completed_reply["status"], "processed")

        first_lines = self._read_raw_ledger_lines()
        self.assertEqual(len(first_lines), 1)
        first_raw_bytes = pathlib.Path(self.ledger_path).read_bytes()
        parsed_first = json.loads(first_lines[0])
        self.assertEqual(set(parsed_first.keys()), {"issuer", "subject", "team", "deleted_at"})
        self.assertEqual(parsed_first["issuer"], self.settings.issuer)
        self.assertEqual(parsed_first["subject"], EARLY_MEMBER_ID)
        self.assertEqual(parsed_first["team"], TEAM_ALPHA)
        self.assertRegex(parsed_first["deleted_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
        self.assertNotIn("@", first_lines[0])
        self.assertNotIn("elif.yilmaz", first_lines[0])
        self.assertNotIn("Elif", first_lines[0])
        self.assertNotIn("Yilmaz", first_lines[0])

        # Repeated deletion request for the same account must not append a duplicate line or alter line 1.
        duplicate_reply = self._delete_member(EARLY_MEMBER_ID)
        self.assertEqual(duplicate_reply["status"], "duplicate")
        self.assertEqual(pathlib.Path(self.ledger_path).read_bytes(), first_raw_bytes)

        # Even if a personal team in Press carried an email-shaped name, the ledger line never stores an email.
        email_named_org_id = "77777777-7777-4777-8777-777777777777"
        self.press.teams[email_named_org_id] = {"name": "kisisel.takim@company-b.example.test", "members": set()}
        email_named_org = self.keycloak.add_organization(email_named_org_id, "personal-org")
        self.now += 15.0
        self._sync_member(
            subject=SECOND_TEAM_MEMBER_ID,
            email="kisisel.takim@company-b.example.test",
            first_name="Mert",
            last_name="Demir",
            organization=email_named_org,
        )
        second_reply = self._delete_member(SECOND_TEAM_MEMBER_ID)
        self.assertEqual(second_reply["status"], "processed")

        all_bytes = pathlib.Path(self.ledger_path).read_bytes()
        # Append-only invariant: previous bytes are an exact prefix of the file after later deletions.
        self.assertTrue(all_bytes.startswith(first_raw_bytes))
        all_lines = self._read_raw_ledger_lines()
        # POST /v1/events settled UNFINISHED_MEMBER_ID once tenant_alpha recovered, plus SECOND_TEAM_MEMBER_ID.
        self.assertEqual(len(all_lines), 3)
        parsed_entries = [json.loads(line) for line in all_lines]
        self.assertEqual(
            [entry["subject"] for entry in parsed_entries],
            [EARLY_MEMBER_ID, UNFINISHED_MEMBER_ID, SECOND_TEAM_MEMBER_ID],
        )
        for entry in parsed_entries:
            self.assertEqual(set(entry.keys()), {"issuer", "subject", "team", "deleted_at"})
        self.assertEqual(parsed_entries[2]["team"], "")
        self.assertNotIn("@", all_bytes.decode("utf-8"))

        # Configuration rejects putting the ledger on the same path as the SQLite database.
        bad_env = {**self._cli_env(), "IDENTITY_SYNC_DELETION_LEDGER": self.db_path}
        with self.assertRaises(ConfigError):
            load_settings(bad_env)

    def test_cc_p186_b_restored_old_database_replays_deletions_after_given_time_via_cli_and_http(self) -> None:
        """CC-P186-B: restoring an old backup and running replay-deletions re-deletes post-backup accounts."""
        # 1. Early account deleted BEFORE the backup snapshot.
        self._sync_member(
            subject=EARLY_MEMBER_ID,
            email="erken.silinen@company-a.example.test",
            first_name="Erken",
            last_name="Silinen",
            organization=self.org_alpha,
        )
        # 2. Second account active at the time the backup snapshot is taken.
        self._sync_member(
            subject=POST_RESTORE_MEMBER_ID,
            email="sonra.silinen@company-a.example.test",
            first_name="Sonra",
            last_name="Silinen",
            organization=self.org_alpha,
        )
        early_delete = self._delete_member(EARLY_MEMBER_ID)
        self.assertEqual(early_delete["status"], "processed")

        # Advance time and take the backup snapshot BEFORE deleting POST_RESTORE_MEMBER_ID.
        self.now += 60.0
        shutil.copy2(self.db_path, self.snapshot_db_path)

        # Delete POST_RESTORE_MEMBER_ID AFTER the backup snapshot.
        self.now += 30.0
        post_backup_delete = self._delete_member(POST_RESTORE_MEMBER_ID)
        self.assertEqual(post_backup_delete["status"], "processed")
        self.assertNotIn(POST_RESTORE_MEMBER_ID, self.keycloak.users)
        self.assertTrue(self.tenant_alpha.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["anonymized"])
        self.assertTrue(self.press.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["anonymized"])

        ledger_entries = [json.loads(line) for line in self._read_raw_ledger_lines()]
        self.assertEqual(len(ledger_entries), 2)
        cutoff_since = ledger_entries[1]["deleted_at"]
        self.assertGreater(cutoff_since, ledger_entries[0]["deleted_at"])

        # --- Part 1: Restore backup and replay via CLI (`replay-deletions`) ---
        self._stop_live_server()
        shutil.copy2(self.snapshot_db_path, self.db_path)
        self._restore_account_on_targets(POST_RESTORE_MEMBER_ID, "sonra.silinen@company-a.example.test")

        writes_before_cli_preview = self._external_write_count()
        preview_code, cli_preview, _stderr = self._run_cli("replay-deletions", "--since", cutoff_since)
        self.assertEqual(preview_code, 0)
        self.assertEqual(self._external_write_count(), writes_before_cli_preview)
        self.assertEqual(cli_preview["since"], cutoff_since)
        self.assertEqual(len(cli_preview["results"]), 1)
        self.assertEqual(cli_preview["results"][0]["event_id"], post_backup_delete["request_id"])
        self.assertEqual(cli_preview["results"][0]["status"], "preview")
        self.assertNotIn(POST_RESTORE_MEMBER_ID, json.dumps(cli_preview))
        self.assertIn(POST_RESTORE_MEMBER_ID, self.keycloak.users)

        exec_code, cli_executed, _stderr = self._run_cli(
            "replay-deletions",
            "--since",
            cutoff_since,
            "--execute",
            "--preview-digest",
            cli_preview["preview_digest"],
            "--approval-id",
            "approval-cli-1",
        )
        self.assertEqual(exec_code, 0)
        self.assertEqual(len(cli_executed["results"]), 1)
        self.assertEqual(cli_executed["results"][0]["status"], "processed")
        self.assertNotIn(POST_RESTORE_MEMBER_ID, self.keycloak.users)
        self.assertTrue(self.tenant_alpha.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["anonymized"])
        self.assertFalse(self.tenant_alpha.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["enabled"])
        self.assertTrue(self.press.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["anonymized"])
        self.assertFalse(self.press.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["enabled"])

        # --- Part 2: Restore backup again and replay via HTTP (`POST /v1/deletions/replay`) ---
        shutil.copy2(self.snapshot_db_path, self.db_path)
        self._restore_account_on_targets(POST_RESTORE_MEMBER_ID, "sonra.silinen@company-a.example.test")
        self._start_live_server()

        # Non-operator clients are forbidden on both preview and execute; unauthenticated gets 401.
        error_schema = CONTRACT["components"]["schemas"]["Error"]
        for forbidden_client in (
            f"site-{TEAM_ALPHA}-service",
            f"site-{TEAM_BETA}-service",
            "ai-agent",
            "press-service",
        ):
            with self.subTest(forbidden_client=forbidden_client):
                denied_status, denied_body = self._post_replay_deletions(
                    {"dry_run": True, "since": cutoff_since}, client_id=forbidden_client
                )
                self.assertEqual((denied_status, denied_body), (403, {"error": "forbidden"}))
                self.assertEqual(schema_errors(denied_body, error_schema, CONTRACT), [])

        unauth_status, unauth_body = self._post_replay_deletions({"dry_run": True, "since": cutoff_since}, client_id=None)
        self.assertEqual((unauth_status, unauth_body), (401, {"error": "unauthorized"}))

        writes_before_http_preview = self._external_write_count()
        preview_req = {"dry_run": True, "since": cutoff_since}
        request_schema = CONTRACT["components"]["schemas"]["DeletionReplayRequest"]
        report_schema = CONTRACT["components"]["schemas"]["DeletionReplayReport"]
        self.assertEqual(schema_errors(preview_req, request_schema, CONTRACT), [])

        http_prev_status, http_preview = self._post_replay_deletions(preview_req)
        self.assertEqual(http_prev_status, 200)
        self.assertEqual(schema_errors(http_preview, report_schema, CONTRACT), [])
        self.assertEqual(self._external_write_count(), writes_before_http_preview)
        self.assertIn(POST_RESTORE_MEMBER_ID, self.keycloak.users)

        # Using a different `since` with the digest of `cutoff_since` must be rejected with 409.
        wrong_since_req = {
            "dry_run": False,
            "since": "2026-01-01T00:00:00Z",
            "preview_digest": http_preview["preview_digest"],
            "approval_id": "approval-wrong-since",
        }
        mismatch_status, mismatch_body = self._post_replay_deletions(wrong_since_req)
        self.assertEqual((mismatch_status, mismatch_body), (409, {"error": "preview_changed"}))
        self.assertIn(POST_RESTORE_MEMBER_ID, self.keycloak.users)

        # Approved HTTP execution re-deletes the restored account.
        execute_req = {
            "dry_run": False,
            "since": cutoff_since,
            "preview_digest": http_preview["preview_digest"],
            "approval_id": "approval-http-1",
        }
        self.assertEqual(schema_errors(execute_req, request_schema, CONTRACT), [])
        http_exec_status, http_executed = self._post_replay_deletions(execute_req)
        self.assertEqual(http_exec_status, 200)
        self.assertEqual(schema_errors(http_executed, report_schema, CONTRACT), [])
        self.assertEqual(len(http_executed["results"]), 1)
        self.assertEqual(http_executed["results"][0]["status"], "processed")
        self.assertNotIn(POST_RESTORE_MEMBER_ID, json.dumps(http_executed))
        self.assertNotIn(POST_RESTORE_MEMBER_ID, self.keycloak.users)
        self.assertTrue(self.tenant_alpha.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["anonymized"])
        self.assertTrue(self.press.user_of(self.settings.issuer, POST_RESTORE_MEMBER_ID)["anonymized"])

    def test_cc_p186_c_second_replay_with_same_ledger_changes_nothing(self) -> None:
        """CC-P186-C: running replay-deletions twice with the same ledger makes zero changes on the second run."""
        self._sync_member(
            subject=POST_RESTORE_MEMBER_ID,
            email="tekrar.deneme@company-a.example.test",
            first_name="Tekrar",
            last_name="Deneme",
            organization=self.org_alpha,
        )
        shutil.copy2(self.db_path, self.snapshot_db_path)
        self.now += 20.0
        deleted_reply = self._delete_member(POST_RESTORE_MEMBER_ID)
        self.assertEqual(deleted_reply["status"], "processed")

        ledger_bytes_before = pathlib.Path(self.ledger_path).read_bytes()
        cutoff_since = json.loads(self._read_raw_ledger_lines()[0])["deleted_at"]

        # Restore old DB and targets, then run replay-deletions the FIRST time.
        self._stop_live_server()
        shutil.copy2(self.snapshot_db_path, self.db_path)
        self._restore_account_on_targets(POST_RESTORE_MEMBER_ID, "tekrar.deneme@company-a.example.test")
        self._start_live_server()

        first_prev_status, first_preview = self._post_replay_deletions({"dry_run": True, "since": cutoff_since})
        self.assertEqual(first_prev_status, 200)
        first_exec_status, first_executed = self._post_replay_deletions(
            {
                "dry_run": False,
                "since": cutoff_since,
                "preview_digest": first_preview["preview_digest"],
                "approval_id": "approval-run-first",
            }
        )
        self.assertEqual(first_exec_status, 200)
        self.assertEqual(first_executed["results"][0]["status"], "processed")
        self.assertEqual(pathlib.Path(self.ledger_path).read_bytes(), ledger_bytes_before)

        # Snapshot external write count and outcomes after the first replay finishes.
        writes_after_first = self._external_write_count()
        outcomes_after_first = self.app.store.deletion_outcomes(TEAM_ALPHA)

        # Run replay-deletions a SECOND time over HTTP with the same ledger and `since`.
        second_prev_status, second_preview = self._post_replay_deletions({"dry_run": True, "since": cutoff_since})
        self.assertEqual(second_prev_status, 200)
        self.assertEqual(second_preview["results"][0]["status"], "duplicate")
        self.assertEqual(second_preview["results"][0]["actions"], [])
        self.assertEqual(self._external_write_count(), writes_after_first)

        second_exec_status, second_executed = self._post_replay_deletions(
            {
                "dry_run": False,
                "since": cutoff_since,
                "preview_digest": second_preview["preview_digest"],
                "approval_id": "approval-run-second",
            }
        )
        self.assertEqual(second_exec_status, 200)
        self.assertEqual(second_executed["results"][0]["status"], "duplicate")
        self.assertEqual(second_executed["results"][0]["actions"], [])
        self.assertEqual(self._external_write_count(), writes_after_first)
        self.assertEqual(self.app.store.deletion_outcomes(TEAM_ALPHA), outcomes_after_first)
        self.assertEqual(pathlib.Path(self.ledger_path).read_bytes(), ledger_bytes_before)

        # Run replay-deletions a SECOND time via CLI as well: still zero target writes and identical ledger.
        self._stop_live_server()
        cli_prev_code, cli_second_preview, _stderr = self._run_cli("replay-deletions", "--since", cutoff_since)
        self.assertEqual(cli_prev_code, 0)
        self.assertEqual(cli_second_preview["results"][0]["status"], "duplicate")
        cli_exec_code, cli_second_executed, _stderr = self._run_cli(
            "replay-deletions",
            "--since",
            cutoff_since,
            "--execute",
            "--preview-digest",
            cli_second_preview["preview_digest"],
            "--approval-id",
            "approval-cli-second",
        )
        self.assertEqual(cli_exec_code, 0)
        self.assertEqual(cli_second_executed["results"][0]["status"], "duplicate")
        self.assertEqual(self._external_write_count(), writes_after_first)
        self.assertEqual(pathlib.Path(self.ledger_path).read_bytes(), ledger_bytes_before)

    def _restore_account_on_targets(self, subject: str, email: str) -> None:
        self.keycloak.add_user(
            {
                **fakes.keycloak_user(subject=subject, email=email),
                "firstName": "Sonra",
                "lastName": "Silinen",
            },
            [self.org_alpha],
        )
        self.press.links[(self.settings.issuer, subject)] = email
        self.press.users[email] = {"enabled": True, "api_keys": ["key-0"]}
        self.press.teams[ORG_ALPHA_ID]["members"].add(email)
        self.tenant_alpha.seed_user(self.settings.issuer, subject, email)

    def test_user_delete_event_and_cli_validation_and_corrupted_ledger_handling(self) -> None:
        """USER_DELETE events also append to the ledger; CLI and HTTP reject invalid inputs and bad ledger lines."""
        self._sync_member(
            subject=EARLY_MEMBER_ID,
            email="admin.silinen@company-a.example.test",
            first_name="Admin",
            last_name="Silinen",
            organization=self.org_alpha,
        )
        self.keycloak.remove_user(EARLY_MEMBER_ID)
        timestamp = int(self.now)
        delete_event = {
            "id": "kc-user-delete-1",
            "kind": "admin",
            "type": "USER_DELETE",
            "realm": fakes.ISSUER_REALM,
            "time": timestamp * 1000,
            "user_id": EARLY_MEMBER_ID,
        }
        raw_event = json.dumps(delete_event).encode("utf-8")
        event_status, event_reply = self._http_request(
            "POST",
            "/v1/events",
            body=raw_event,
            headers={
                "Content-Type": "application/json",
                "X-Identity-Sync-Timestamp": str(timestamp),
                "X-Identity-Sync-Signature": sign(raw_event, timestamp),
            },
        )
        self.assertEqual(event_status, 202)
        self.assertEqual(event_reply["status"], "processed")

        recorded_lines = self._read_raw_ledger_lines()
        self.assertEqual(len(recorded_lines), 1)
        recorded_entry = json.loads(recorded_lines[0])
        self.assertEqual(set(recorded_entry.keys()), {"issuer", "subject", "team", "deleted_at"})
        self.assertEqual(recorded_entry["subject"], EARLY_MEMBER_ID)
        self.assertEqual(recorded_entry["team"], TEAM_ALPHA)
        self.assertNotIn("@", recorded_lines[0])

        # Invalid CLI flags exit with code 2 without touching any target.
        for bad_cli_args in (
            ("replay-deletions",),
            ("replay-deletions", "--since", "not-a-utc-timestamp"),
            ("replay-deletions", "--since", "2026-11-18T00:00:00Z", "--execute"),
            (
                "replay-deletions",
                "--since",
                "2026-11-18T00:00:00Z",
                "--dry-run",
                "--execute",
                "--preview-digest",
                "a" * 64,
                "--approval-id",
                "approval-bad",
            ),
        ):
            with self.subTest(bad_cli_args=bad_cli_args):
                with self.assertRaises(SystemExit) as stopped, contextlib.redirect_stderr(io.StringIO()):
                    cli.main(list(bad_cli_args), env=self._cli_env())
                self.assertEqual(stopped.exception.code, 2)

        # A corrupted ledger file surfaces 500 storage_failed on HTTP and exit code 2 on CLI.
        with open(self.ledger_path, "a", encoding="utf-8") as broken_handle:
            broken_handle.write('{"unexpected":"field"}\n')
        corrupted_status, corrupted_body = self._post_replay_deletions(
            {"dry_run": True, "since": "2026-11-18T00:00:00Z"}
        )
        self.assertEqual((corrupted_status, corrupted_body), (500, {"error": "storage_failed"}))
        cli_corrupted_code, _cli_out, cli_err = self._run_cli(
            "replay-deletions", "--since", "2026-11-18T00:00:00Z"
        )
        self.assertEqual(cli_corrupted_code, 2)
        self.assertIn("storage error", cli_err)


if __name__ == "__main__":
    unittest.main()
