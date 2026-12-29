# SPDX-License-Identifier: MIT
"""CC-P185: expose completed team deletion outcomes on GET /v1/deletion-outcomes.

Acceptance criteria:
- CC-P185-A: two account deletions complete in one team. GET /v1/deletion-outcomes?team=<team>
  returns both completed outcomes with operation_id, team, deleted_at and deleted_count, without
  personal fields (email, name, subject or record names), and excludes unfinished deletions.
- CC-P185-B: requesting another team's outcomes never returns the first team's outcomes.
- CC-P185-C: an unauthorized service client receives HTTP 403.

The test runs a local identity-sync HTTP server against FakeKeycloak, FakePress and two FakeTenant
servers without external network access, and exercises Press's real IdentitySyncDeletionEventSource
and sync_deletion_history endpoint over loopback HTTP against the real identity-sync server.
"""

from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import pathlib
import sys
import threading
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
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
PRESS_APP_ROOT = REPO_ROOT / "apps" / "press_tr"
CONTRACT = load_yaml((REPO_ROOT / "contracts" / "identity_sync.openapi.yaml").read_text(encoding="utf-8"))

TEAM_ALPHA = "company-a"
TEAM_BETA = "company-b"
ORG_ALPHA_ID = "22222222-2222-4222-8222-222222222222"
ORG_BETA_ID = "33333333-3333-4333-8333-333333333333"
FIRST_MEMBER_ID = "11111111-1111-4111-8111-111111111111"
SECOND_MEMBER_ID = "44444444-4444-4444-8444-444444444444"
UNFINISHED_MEMBER_ID = "55555555-5555-4555-8555-555555555555"
BETA_MEMBER_ID = "66666666-6666-4666-8666-666666666666"
HISTORY_DOCTYPE = "PTR Deletion History"


class _LoopbackHttpResponse:
    """Streamable HTTP response wrapper around a real loopback http.client response."""

    def __init__(self, status_code: int, payload_bytes: bytes) -> None:
        self.status_code = status_code
        self._payload_bytes = payload_bytes
        self.closed = False
        self.raw = SimpleNamespace(read=self._read)

    def _read(self, limit: int = -1, decode_content: bool = True) -> bytes:
        del decode_content
        if limit is None or limit < 0:
            return self._payload_bytes
        return self._payload_bytes[:limit]

    def close(self) -> None:
        self.closed = True


def _loopback_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    timeout: tuple[float, float] | float | None = None,
    allow_redirects: bool = False,
    stream: bool = False,
) -> _LoopbackHttpResponse:
    """Execute a real HTTP GET over 127.0.0.1 to the running identity-sync server."""
    del allow_redirects, stream
    parsed = urlsplit(url)
    if parsed.hostname != "127.0.0.1" or parsed.port is None:
        raise AssertionError(f"test must stay on 127.0.0.1 loopback: {url}")
    query_text = urlencode(params or {})
    request_target = f"{parsed.path}?{query_text}" if query_text else parsed.path
    read_timeout = timeout[1] if isinstance(timeout, tuple) else (timeout or 10.0)
    connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=read_timeout)
    try:
        connection.request("GET", request_target, headers=dict(headers or {}))
        reply = connection.getresponse()
        return _LoopbackHttpResponse(reply.status, reply.read())
    except OSError as exc:
        raise RuntimeError(str(exc)) from exc
    finally:
        connection.close()


def _exchange_client_credentials(keycloak_url: str, client_id: str, client_credential: str) -> str:
    """Request a bearer credential from FakeKeycloak's OIDC endpoint over loopback HTTP."""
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
        body = json.loads(reply.read().decode("utf-8"))
        if reply.status != 200 or not isinstance(body, dict):
            raise RuntimeError("FakeKeycloak refused client credentials")
        return str(body["access_token"])
    finally:
        connection.close()


class _PressPermissionDenied(Exception):
    http_status_code = 403


class _PressValidationFailed(Exception):
    http_status_code = 417


class _PressDuplicateEntry(Exception):
    pass


class _PressSiteHarness:
    """In-memory Frappe site harness running real press_tr deletion_history against live identity-sync."""

    def __init__(
        self,
        *,
        identity_sync_url: str,
        keycloak_url: str,
        client_id: str,
        client_credential: str,
        teams: tuple[str, ...] = (TEAM_ALPHA, TEAM_BETA),
    ) -> None:
        self.identity_sync_url = identity_sync_url
        self.keycloak_url = keycloak_url
        self.client_id = client_id
        self.client_credential = client_credential
        self.allowed_teams = set(teams)
        self.stored_records: dict[str, dict[str, object]] = {}

    def modules(self) -> dict[str, ModuleType]:
        framework = ModuleType("frappe")
        framework.__path__ = []
        framework.PermissionError = _PressPermissionDenied
        framework.ValidationError = _PressValidationFailed
        framework.DuplicateEntryError = _PressDuplicateEntry
        framework._ = lambda text, context=None: text
        framework.whitelist = lambda **_options: lambda function: function
        framework.session = SimpleNamespace(user="operator@example.test")
        framework.conf = SimpleNamespace(
            identity_sync_url=self.identity_sync_url,
            press_service_client_secret=self.client_credential,
        )

        def only_for(role_name: str) -> None:
            if role_name != "System Manager":
                raise _PressPermissionDenied(role_name)

        def throw(message: str, exc=None, title=None) -> None:
            del title
            raise (exc or _PressValidationFailed)(message)

        def has_permission(doctype: str, ptype: str = "read", doc=None) -> bool:
            del doc
            return doctype == HISTORY_DOCTYPE and ptype in {"create", "read"}

        def get_doc(first_arg: object, second_arg: object = None) -> SimpleNamespace:
            if isinstance(first_arg, str):
                if first_arg != "Team" or str(second_arg) not in self.allowed_teams:
                    raise _PressPermissionDenied(str(second_arg))
                return SimpleNamespace(name=second_arg, check_permission=lambda _perm: None)
            if not isinstance(first_arg, dict):
                raise AssertionError("expected document dictionary")
            payload = dict(first_arg)

            def insert(*, set_name: str | None = None, ignore_permissions: bool = False) -> SimpleNamespace:
                if ignore_permissions or not set_name:
                    raise AssertionError("expected permission-checked deterministic insert")
                if set_name in self.stored_records:
                    raise _PressDuplicateEntry(set_name)
                stored_entry = {
                    "name": set_name,
                    "team": payload["team"],
                    "operation_id": payload["operation_id"],
                    "deleted_at": payload["deleted_at"],
                    "deleted_count": payload["deleted_count"],
                }
                self.stored_records[set_name] = stored_entry
                return SimpleNamespace(**stored_entry)

            return SimpleNamespace(insert=insert, **payload)

        def get_value(doctype: str, name: str, fields: list[str], as_dict: bool = False, for_update: bool = False):
            if doctype != HISTORY_DOCTYPE or not as_dict or not for_update:
                raise AssertionError("unexpected get_value call")
            existing = self.stored_records.get(name)
            if existing is None:
                return None
            return {field_name: existing.get(field_name) for field_name in fields}

        def get_list(
            doctype: str,
            filters: dict[str, object] | None = None,
            fields: list[str] | None = None,
            order_by: str | None = None,
            limit_page_length: int | None = None,
        ) -> list[dict[str, object]]:
            del order_by
            if doctype != HISTORY_DOCTYPE:
                raise AssertionError(f"unexpected doctype {doctype}")
            filter_map = dict(filters or {})
            requested_team = filter_map.get("team")
            matching = []
            for stored_entry in self.stored_records.values():
                if requested_team is not None and stored_entry["team"] != requested_team:
                    continue
                name_filter = filter_map.get("name")
                if isinstance(name_filter, list) and name_filter[0] == ">":
                    if not str(stored_entry["name"]) > str(name_filter[1]):
                        continue
                matching.append(stored_entry)
            matching.sort(key=lambda entry: str(entry["name"]))
            if limit_page_length is not None:
                matching = matching[:limit_page_length]
            return [{field_name: entry.get(field_name) for field_name in (fields or [])} for entry in matching]

        framework.only_for = only_for
        framework.throw = throw
        framework.has_permission = has_permission
        framework.get_doc = get_doc
        framework.get_list = get_list
        framework.db = SimpleNamespace(get_value=get_value)
        framework.utils = ModuleType("frappe.utils")

        deletion_module = ModuleType("press_tr.press_identity.deletion")
        deletion_module.DELETION_CONNECT_TIMEOUT = 5
        deletion_module.KEY_REMOVAL_TIMEOUT = 10
        deletion_module.service_token = lambda configured_credential: _exchange_client_credentials(
            self.keycloak_url, self.client_id, configured_credential
        )

        requests_module = ModuleType("requests")
        requests_module.RequestException = RuntimeError
        requests_module.ReadTimeout = TimeoutError
        requests_module.get = _loopback_get

        api_package = ModuleType("press_tr.api")
        api_package.__path__ = [str(PRESS_APP_ROOT / "press_tr" / "api")]

        return {
            "frappe": framework,
            "frappe.utils": framework.utils,
            "press_tr.api": api_package,
            "press_tr.press_identity.deletion": deletion_module,
            "requests": requests_module,
        }

    def sync_team_from_identity_sync(self, team_name: str) -> dict[str, object]:
        domain_path = PRESS_APP_ROOT / "press_tr" / "press_identity" / "deletion_history.py"
        endpoint_path = PRESS_APP_ROOT / "press_tr" / "api" / "deletion_history.py"
        with patch.dict(sys.modules, self.modules()):
            sys.modules.pop("press_tr.press_identity.deletion_history", None)
            sys.modules.pop("press_tr.api.deletion_history", None)
            try:
                domain_spec = importlib.util.spec_from_file_location(
                    "press_tr.press_identity.deletion_history", domain_path
                )
                endpoint_spec = importlib.util.spec_from_file_location(
                    "press_tr.api.deletion_history", endpoint_path
                )
                if (
                    domain_spec is None
                    or domain_spec.loader is None
                    or endpoint_spec is None
                    or endpoint_spec.loader is None
                ):
                    raise ImportError("cannot load press_tr deletion_history modules")
                domain_module = importlib.util.module_from_spec(domain_spec)
                sys.modules["press_tr.press_identity.deletion_history"] = domain_module
                domain_spec.loader.exec_module(domain_module)

                endpoint_module = importlib.util.module_from_spec(endpoint_spec)
                sys.modules["press_tr.api.deletion_history"] = endpoint_module
                endpoint_spec.loader.exec_module(endpoint_module)

                return endpoint_module.sync_deletion_history(team_name)
            finally:
                sys.modules.pop("press_tr.api.deletion_history", None)
                sys.modules.pop("press_tr.press_identity.deletion_history", None)


class DeletionOutcomesEndpointTest(unittest.TestCase):
    def setUp(self) -> None:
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

        tenants = (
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
        fakes.without_repeat_spacing(self)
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
        self.base_url = f"http://127.0.0.1:{self.port}"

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
        status, reply = self._http_request(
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
        self.assertEqual(reply["status"], "processed")

    def _delete_member(self, subject: str) -> dict[str, object]:
        bearer = self._bearer_for("press-service")
        payload = {
            "issuer": self.settings.issuer,
            "subject": subject,
            "reauthenticated_at": int(self.now) - 5,
        }
        status, reply = self._http_request(
            "POST",
            "/v1/account-deletions",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        if not isinstance(reply, dict):
            raise AssertionError("expected JSON object from /v1/account-deletions")
        return reply

    def _get_outcomes(self, query: str, *, client_id: str | None = "press-service", body: bytes | None = None):
        headers: dict[str, str] = {}
        if client_id is not None:
            headers["Authorization"] = f"Bearer {self._bearer_for(client_id)}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        return self._http_request("GET", f"/v1/deletion-outcomes{query}", body=body, headers=headers)

    def test_cc_p185_a_two_completed_deletions_return_two_sanitized_outcomes_to_press(self) -> None:
        """CC-P185-A: two completed deletions in one team return two sanitized outcomes; Press syncs both."""
        self._sync_member(
            subject=FIRST_MEMBER_ID,
            email="elif.yilmaz@company-a.example.test",
            first_name="Elif",
            last_name="Yilmaz",
            organization=self.org_alpha,
        )
        self._sync_member(
            subject=SECOND_MEMBER_ID,
            email="deniz.kaya@company-a.example.test",
            first_name="Deniz",
            last_name="Kaya",
            organization=self.org_alpha,
        )
        self._sync_member(
            subject=UNFINISHED_MEMBER_ID,
            email="yarim.kalan@company-a.example.test",
            first_name="Yarim",
            last_name="Kalan",
            organization=self.org_alpha,
        )

        first_deletion = self._delete_member(FIRST_MEMBER_ID)
        self.now += 5.0
        second_deletion = self._delete_member(SECOND_MEMBER_ID)
        self.assertEqual(first_deletion["status"], "processed")
        self.assertEqual(second_deletion["status"], "processed")

        # An unfinished deletion in the same team must not appear in completed outcomes.
        self.tenant_alpha.on("POST", fakes.TENANT_ANONYMIZE, (503, None))
        unfinished_deletion = self._delete_member(UNFINISHED_MEMBER_ID)
        self.assertEqual(unfinished_deletion["status"], "dead_lettered")
        self.tenant_alpha.on("POST", fakes.TENANT_ANONYMIZE, fakes.DONE)

        with self.assertLogs("identity_sync", level="INFO") as captured_logs:
            status, payload = self._get_outcomes(f"?team={TEAM_ALPHA}")

        self.assertEqual(status, 200)
        outcome_schema = CONTRACT["components"]["schemas"]["DeletionOutcomeList"]
        self.assertEqual(schema_errors(payload, outcome_schema, CONTRACT), [])
        outcomes = payload["outcomes"]
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(
            [entry["operation_id"] for entry in outcomes],
            [first_deletion["request_id"], second_deletion["request_id"]],
        )
        for entry in outcomes:
            self.assertEqual(
                set(entry.keys()),
                {"operation_id", "team", "deleted_at", "deleted_count"},
            )
            self.assertEqual(entry["team"], TEAM_ALPHA)
            self.assertEqual(entry["deleted_count"], 1)
            self.assertRegex(entry["operation_id"], r"^del-[0-9a-f]{40}$")
            self.assertRegex(entry["deleted_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")

        # Exercise the real Press client (IdentitySyncDeletionEventSource + sync_deletion_history) against this server.
        press_site = _PressSiteHarness(
            identity_sync_url=self.base_url,
            keycloak_url=self.keycloak.url,
            client_id="press-service",
            client_credential=self.client_credentials["press-service"],
        )
        first_sync = press_site.sync_team_from_identity_sync(TEAM_ALPHA)
        second_sync = press_site.sync_team_from_identity_sync(TEAM_ALPHA)
        self.assertEqual(first_sync["team"], TEAM_ALPHA)
        self.assertEqual(first_sync["total_deleted"], 2)
        self.assertEqual(len(first_sync["entries"]), 2)
        self.assertEqual(second_sync, first_sync)
        self.assertEqual(
            [entry["operation_id"] for entry in first_sync["entries"]],
            [first_deletion["request_id"], second_deletion["request_id"]],
        )

        # Personal data check across the HTTP reply, Press storage, SQLite dump of completed rows and logs.
        combined_serialized = "\n".join(
            [
                json.dumps(payload),
                json.dumps(first_sync),
                json.dumps(press_site.stored_records, default=str),
                "\n".join(captured_logs.output),
            ]
        )
        sqlite_dump = "\n".join(self.app.store._db.iterdump())
        for personal_fragment in (
            "elif.yilmaz",
            "deniz.kaya",
            "yarim.kalan",
            "Elif",
            "Yilmaz",
            "Deniz",
            "Kaya",
            FIRST_MEMBER_ID,
            SECOND_MEMBER_ID,
        ):
            self.assertNotIn(personal_fragment, combined_serialized)
            self.assertNotIn(personal_fragment, sqlite_dump)

    def test_cc_p185_b_other_team_request_never_returns_first_team_outcomes(self) -> None:
        """CC-P185-B: asking for another team's outcomes never returns the first team's outcomes."""
        self._sync_member(
            subject=FIRST_MEMBER_ID,
            email="elif.yilmaz@company-a.example.test",
            first_name="Elif",
            last_name="Yilmaz",
            organization=self.org_alpha,
        )
        self._sync_member(
            subject=SECOND_MEMBER_ID,
            email="deniz.kaya@company-a.example.test",
            first_name="Deniz",
            last_name="Kaya",
            organization=self.org_alpha,
        )
        first_alpha = self._delete_member(FIRST_MEMBER_ID)
        second_alpha = self._delete_member(SECOND_MEMBER_ID)
        self.assertEqual(first_alpha["status"], "processed")
        self.assertEqual(second_alpha["status"], "processed")

        status_empty_beta, beta_empty_payload = self._get_outcomes(f"?team={TEAM_BETA}")
        self.assertEqual(status_empty_beta, 200)
        self.assertEqual(beta_empty_payload, {"outcomes": []})

        press_site = _PressSiteHarness(
            identity_sync_url=self.base_url,
            keycloak_url=self.keycloak.url,
            client_id="press-service",
            client_credential=self.client_credentials["press-service"],
        )
        beta_history_before = press_site.sync_team_from_identity_sync(TEAM_BETA)
        self.assertEqual(beta_history_before, {"team": TEAM_BETA, "total_deleted": 0, "entries": []})

        # Now complete one deletion in company-b and verify both teams stay strictly isolated.
        self._sync_member(
            subject=BETA_MEMBER_ID,
            email="mert.demir@company-b.example.test",
            first_name="Mert",
            last_name="Demir",
            organization=self.org_beta,
        )
        beta_deletion = self._delete_member(BETA_MEMBER_ID)
        self.assertEqual(beta_deletion["status"], "processed")

        status_beta, beta_payload = self._get_outcomes(f"?team={TEAM_BETA}")
        self.assertEqual(status_beta, 200)
        self.assertEqual([entry["operation_id"] for entry in beta_payload["outcomes"]], [beta_deletion["request_id"]])
        self.assertEqual([entry["team"] for entry in beta_payload["outcomes"]], [TEAM_BETA])

        beta_history_after = press_site.sync_team_from_identity_sync(TEAM_BETA)
        self.assertEqual(beta_history_after["total_deleted"], 1)
        self.assertEqual([entry["operation_id"] for entry in beta_history_after["entries"]], [beta_deletion["request_id"]])
        for alpha_id in (first_alpha["request_id"], second_alpha["request_id"]):
            self.assertNotIn(alpha_id, json.dumps(beta_payload))
            self.assertNotIn(alpha_id, json.dumps(beta_history_after))

    def test_cc_p185_c_unauthorized_callers_get_403_and_invalid_queries_get_400(self) -> None:
        """CC-P185-C: callers outside deletion_azp receive 403; missing or invalid team receives 400."""
        error_schema = CONTRACT["components"]["schemas"]["Error"]
        for forbidden_client in (
            f"site-{TEAM_ALPHA}-service",
            f"site-{TEAM_BETA}-service",
            "ai-agent",
            "identity-sync-operator",
        ):
            with self.subTest(client_id=forbidden_client):
                status, error_payload = self._get_outcomes(f"?team={TEAM_ALPHA}", client_id=forbidden_client)
                self.assertEqual((status, error_payload), (403, {"error": "forbidden"}))
                self.assertEqual(schema_errors(error_payload, error_schema, CONTRACT), [])

                unauthorized_press = _PressSiteHarness(
                    identity_sync_url=self.base_url,
                    keycloak_url=self.keycloak.url,
                    client_id=forbidden_client,
                    client_credential=self.client_credentials[forbidden_client],
                )
                with self.assertRaises(Exception) as caught:
                    unauthorized_press.sync_team_from_identity_sync(TEAM_ALPHA)
                self.assertEqual(getattr(caught.exception, "code", None), 502)

        # Unauthenticated or unlisted callers receive 401 before query validation.
        status_missing_auth, payload_missing_auth = self._get_outcomes(f"?team={TEAM_ALPHA}", client_id=None)
        self.assertEqual((status_missing_auth, payload_missing_auth), (401, {"error": "unauthorized"}))
        status_unlisted, payload_unlisted = self._get_outcomes(f"?team={TEAM_ALPHA}", client_id="unlisted-client")
        self.assertEqual((status_unlisted, payload_unlisted), (401, {"error": "unauthorized"}))

        # Required `team` parameter and input validation checks.
        for bad_query in (
            "",
            "?team=",
            "?team=%20%20",
            "?team=company-a&team=company-b",
            "?team=company-a&limit=10",
            "?team=company%0Aa",
            "?team=" + ("t" * 141),
        ):
            with self.subTest(query=bad_query):
                bad_status, bad_payload = self._get_outcomes(bad_query)
                self.assertEqual((bad_status, bad_payload), (400, {"error": "bad_request"}))
                self.assertEqual(schema_errors(bad_payload, error_schema, CONTRACT), [])

        body_status, body_payload = self._get_outcomes(f"?team={TEAM_ALPHA}", body=b"{}")
        self.assertEqual((body_status, body_payload), (400, {"error": "bad_request"}))

        post_status, post_payload = self._http_request(
            "POST",
            f"/v1/deletion-outcomes?team={TEAM_ALPHA}",
            body=b"{}",
            headers={
                "Authorization": f"Bearer {self._bearer_for('press-service')}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual((post_status, post_payload), (405, {"error": "method_not_allowed"}))

    def test_preexisting_tenant_account_deletion_records_outcome_for_matching_team_only(self) -> None:
        """A pre-existing tenant account deleted without a prior sync event still records its team outcome."""
        self.tenant_alpha.seed_user(self.settings.issuer, FIRST_MEMBER_ID, "preexisting@company-a.example.test")
        self.press.seed_member(self.settings.issuer, FIRST_MEMBER_ID, "preexisting@company-a.example.test", ORG_ALPHA_ID)
        self.keycloak.add_user(
            fakes.keycloak_user(subject=FIRST_MEMBER_ID, email="preexisting@company-a.example.test"),
            [self.org_alpha],
        )

        deletion_reply = self._delete_member(FIRST_MEMBER_ID)
        self.assertEqual(deletion_reply["status"], "processed")

        alpha_status, alpha_payload = self._get_outcomes(f"?team={TEAM_ALPHA}")
        beta_status, beta_payload = self._get_outcomes(f"?team={TEAM_BETA}")
        self.assertEqual(alpha_status, 200)
        self.assertEqual([entry["operation_id"] for entry in alpha_payload["outcomes"]], [deletion_reply["request_id"]])
        self.assertEqual([entry["team"] for entry in alpha_payload["outcomes"]], [TEAM_ALPHA])
        self.assertEqual((beta_status, beta_payload), (200, {"outcomes": []}))


if __name__ == "__main__":
    unittest.main()
